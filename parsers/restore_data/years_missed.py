import os
import re
import tempfile
import typing as ty
from datetime import date
from html import unescape
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pandas as pd
from sqlalchemy import bindparam, text
from parsers.wikipedia.wiki_pages import WikiAirport, WikiAirportPage
from parsers.wikipedia.wiki_utils import _WikiHTML, _WikiNode, remove_link
from parsers.restore_data.links import update_links
from src.config import CONFIG
from src.sql_utils import read_sql
from parsers.utils import get_driver

driver = None
COLUMNS = ['airline', 'destination', 'remark', 'date', 'origin']
BLACK_LIST = frozenset()  # Коды аэропортов, исключённых из поиска новых ссылок.
REPORT_KEYS = ('restored', 'delete_candidates', 'needs_review', 'errors', 'rejected')


def _codes(airports):
    if airports is None:
        return []
    if isinstance(airports, str):
        airports = [airports]
    return sorted({str(code).strip().upper() for code in airports})


def _query_links(airports: ty.Union[list, None], years=None, missing_only=False, match_by='date'):
    """The registry is the only source of expected snapshots."""

    conditions = ['l.link IS NOT NULL', "btrim(l.link) <> ''", 'l.iata IS NOT NULL']
    params = {}
    if _codes(airports):
        conditions.append('l.iata IN :airports')
        params['airports'] = _codes(airports)

    if years is not None:
        years = sorted({int(year) for year in years})
        if not years:
            return pd.DataFrame(columns=['iata', 'date', 'link'])
        conditions.append("extract(year FROM l.date)::integer IN :years")
        params['years'] = years

    if missing_only:
        same_date = ('d.date::date = l.date::date' if match_by == 'date' else
                     'extract(year FROM d.date) = extract(year FROM l.date)')
        conditions.append(f"""NOT EXISTS (
            SELECT 1 FROM wikipedia.airlines_and_destinations d
            WHERE d.origin = l.iata AND {same_date}
        )""")

    query = text("""
        SELECT DISTINCT l.iata, l.date::date AS date, l.link
        FROM wikipedia.links l
        WHERE l.link like '%%wikipedia%%' AND 
    """ + ' AND '.join(conditions) + ' ORDER BY l.iata, date, l.link')
    
    for key in params:
        query = query.bindparams(bindparam(key, expanding=True))

    df =  read_sql(query, params=params)
    raw_files = [f.replace(".xlsx", "") for f in os.listdir(f'{CONFIG.LEGACY_PARSERS_ROOT}/parsers/wikipedia/raw files')]
    return df.query("iata not in @raw_files")


def _saved_paths(iata):
    base = Path('d:/Sasha/Самолёты/Flightradar24 project') / 'parsers' / 'wikipedia'
    return [base / folder / filename
            for folder in ('in progress', 'completed')
            for filename in (f'{iata}_new.xlsx', f'{iata}.xlsx')]


def _read_saved(iata):
    frames = []
    for path in _saved_paths(iata):
        if path.exists():
            frame = pd.read_excel(path)
            frame = frame.loc[:, ~frame.columns.astype(str).str.startswith('Unnamed:')]
            if 'origin' in frame:
                frame = frame.loc[frame['origin'].eq(iata)].copy()
            else:
                frame['origin'] = iata
            frames.append(frame)

    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=COLUMNS)


def _date_key(value, match_by):
    value = pd.Timestamp(value)
    return value.year if match_by == 'year' else value.date()


def get_missing_links(airports: ty.Union[list, None], source='db', match_by='date', include_staged=True):
    """Return registry links missing in DB or Excel.

    date: compare exact calendar dates; year: any snapshot in that year suffices.
    For source='db', include_staged also checks existing Excel output, so a
    rerun does not parse snapshots that have already been restored locally.
    No synthetic year ranges, month restrictions or airport exclusions apply.
    """
    if source not in ('db', 'file'):
        raise ValueError("source must be 'db' or 'file'")
    
    links = _query_links(airports, missing_only=source == 'db', match_by=match_by)
    if links.empty:
        return links
    
    if source == 'file' or include_staged:
        keep = pd.Series(True, index=links.index)
        for iata, group in links.groupby('iata'):
            saved = _read_saved(iata)
            dates = pd.to_datetime(saved['date'], errors='raise').dropna()
            existing = {_date_key(date, match_by) for date in dates}
            keep.loc[group.index] = [_date_key(date, match_by) not in existing for date in group['date']]

        links = links.loc[keep]

    return links.reset_index(drop=True)


def get_missing_dates_for_airport(iata, source='db', match_by='date', include_staged=True):
    """Compatibility wrapper: missing years represented in wikipedia.links."""
    links = get_missing_links([iata], source, match_by, include_staged)
    return sorted({pd.Timestamp(date).year for date in links['date']})


def _as_data(links):
    data = {}
    for row in links.itertuples(index=False):
        data.setdefault(row.iata, []).append({'date': row.date, 'link': row.link})
    return data


def _empty_result_status(browser, link):
    """A parsing failure or an error page is not evidence for deletion."""
    source = browser.page_source or ''
    if 'mw-parser-output' not in source:
        return 'errors', 'Не подтверждена загрузка статьи Wikipedia'
    
    title = re.search(r'<title\b[^>]*>(.*?)</title>', source, re.I | re.S)
    expected = parse_qs(urlparse(link).query).get('title', [''])[0].replace('_', ' ')
    actual = unescape(re.sub(r'<[^>]+>', '', title.group(1))) if title else ''
    normalize = lambda value: re.sub(r'\s+', ' ', value).strip().casefold()

    if not expected or normalize(expected) not in normalize(actual):
        return 'errors', 'Загружена другая страница или не удалось проверить заголовок'
    
    headings = {}
    for node in _WikiHTML(source).root.walk():
        if node.tag in ('h1', 'h2', 'h3', 'h4', 'h5', 'h6'):
            level = int(node.tag[1])
            headings = {key: value for key, value in headings.items() if key < level}
            headings[level] = normalize(node.text())
            continue

        section = ' / '.join(headings.values())
        if re.search(r'\b(cargo|freight|former|defunct|lounges?)\b', section):
            continue

        if node.tag == 'tr':
            cells = [cell for cell in node.children
                     if isinstance(cell, _WikiNode) and cell.tag in ('th', 'td')]
            labels = {normalize(remove_link(cell.text())) for cell in cells}
            if labels & {'airline', 'airlines'} and labels & {'destination', 'destinations'}:
                return 'needs_review', 'Есть таблица авиакомпаний и направлений, но парсер вернул 0 строк'

        if node.tag == 'li' and re.search(r'\b(airlines?|destinations?|passenger|charters?)\b', section):
            # Check the item's own text. Nested lists are visited separately.
            own_text = ''.join(
                child if isinstance(child, str) else child.text()
                for child in node.children
                if isinstance(child, str) or child.tag not in ('ul', 'ol')
            )
            if re.fullmatch(r'[^()]+?\s*\(\s*[^()\s][\s\S]*\)\s*', remove_link(own_text)):
                return 'needs_review', 'Есть список маршрутов, но парсер вернул 0 строк'

    return 'delete_candidates', 'Нет таблицы авиакомпаний и направлений или списка маршрутов'



def _save_restored(iata, restored):
    """Keep the existing Excel workflow; DB import remains a separate step."""
    existing = _read_saved(iata)
    frame = pd.concat([existing, restored], ignore_index=True)
    frame['date'] = pd.to_datetime(frame['date'], errors='raise').dt.normalize()
    frame = frame.drop_duplicates(subset=COLUMNS).reset_index(drop=True)
    new_path, old_path = _saved_paths(iata)[:2]
    path = new_path if new_path.exists() or not old_path.exists() else old_path
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, suffix='.xlsx')
    os.close(descriptor)

    try:
        frame.to_excel(temporary, index=False)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.remove(temporary)

    return str(path)

#TODO: проверить парсер - обработать замечание. может быть колонка с авиакомпаниями, но не быть направлений
def parse_selected_links(data, manual_accept=False, register_links=False, unregistered=False):
    """Parse supplied snapshots, save accepted results and report empty pages.

    Returns restored/delete_candidates/needs_review/errors/rejected lists.
    Candidates are printed only; no DELETE is executed.
    For unregistered snapshots, try alternatives until one is accepted per year.
    """
    global driver
    report = {key: [] for key in REPORT_KEYS}
    if unregistered:
        report['no_routes'] = []
    owns_driver = False
    seen = set()
    accepted_years = set()
    try:
        for iata, items in data.items():
            for item in items:
                entry = {'iata': iata, 'date': item['date'], 'link': item['link']}
                try:
                    entry['date'] = pd.Timestamp(entry['date']).date()
                    key = (iata, entry['date'], entry['link'])
                    year_key = (iata, entry['date'].year)
                    if key in seen or (unregistered and year_key in accepted_years):
                        continue

                    seen.add(key)
                    if driver is None:
                        driver = get_driver()
                        owns_driver = True
                    page = WikiAirportPage(entry['link'], driver)
                    page.reflect()
                    frame = page.get_flights()
                    
                    if frame.empty:
                        status, reason = _empty_result_status(driver, entry['link'])
                        if unregistered and status == 'delete_candidates':
                            status = 'no_routes'
                        entry['reason'] = reason
                        report[status].append(entry)
                        label = {
                            'delete_candidates': 'КАНДИДАТ НА УДАЛЕНИЕ',
                            'no_routes': 'НЕТ МАРШРУТОВ',
                            'needs_review': 'ПРОВЕРИТЬ ПАРСЕР',
                            'errors': 'ОШИБКА',
                        }[status]
                        print(f"{label}: {iata} | {entry['date']} | {entry['link']} | {reason}")
                        continue

                    frame = frame.copy()
                    frame['date'] = entry['date']
                    frame['origin'] = iata
                    if manual_accept:
                        print(frame)
                        if input(f"Сохранить {iata} за {entry['date']}? [y/N] ").strip().lower() != 'y':
                            report['rejected'].append(entry)
                            continue
                    if register_links:
                        update_links({iata: items}) 

                    entry['file'] = _save_restored(iata, frame)
                    entry['rows'] = len(frame)
                    report['restored'].append(entry)
                    accepted_years.add(year_key)
                    print(f"ВОССТАНОВЛЕНО: {iata} | {entry['date']} | {len(frame)} строк")
                
                except Exception as exc:
                    # Continue with other links; never mark exceptions for deletion.
                    entry['reason'] = f'{type(exc).__name__}: {exc}'
                    report['errors'].append(entry)
                    print(f"ОШИБКА: {iata} | {entry['date']} | {entry['link']} | {entry['reason']}")
    
    finally:
        if owns_driver and driver is not None:
            driver.quit()
            driver = None
    
    return report


def parse_selected_years(data, manual_accept=False):
    """Parse only the years already represented in the registry."""
    selected = {}
    for iata, years in data.items():
        selected.update(_as_data(_query_links([iata], years)))
    return parse_selected_links(selected, manual_accept=manual_accept)


def restore_missing_data(airports, match_only=False, manual_accept=True, source='db', match_by='date', include_staged=True):
    """Restore missing registry snapshots; match_only does not open Selenium.

    Excel output is saved under Config.FOLDER/parsers/wikipedia/in progress.
    Data and links are not automatically inserted/deleted in the database.
    """
    links = get_missing_links(airports, source, match_by, include_staged)
    data = _as_data(links)
    for iata, items in data.items():
        print(f"{iata}: {len(items)} ссылок без данных")
        for item in items:
            print(f"  {item['date']} | {item['link']}")

    if match_only:
        return data
    
    return parse_selected_links(data, manual_accept=manual_accept)



def _query_unregistered_years(airports, black_list):
    codes = _codes(airports)
    if airports is not None and not codes:
        return pd.DataFrame(columns=['iata', 'year', 'article_link'])

    params = {'last_year': date.today().year}
    conditions = ['d.origin IS NOT NULL']
    if codes:
        conditions.append('d.origin IN :airports')
        params['airports'] = codes
    excluded = _codes([*BLACK_LIST, *_codes(black_list)])
    if excluded:
        conditions.append('d.origin NOT IN :excluded')
        params['excluded'] = excluded

    query = text("""
        WITH flight_years AS (
            SELECT DISTINCT d.origin AS iata, extract(year FROM d.date)::integer AS year
            FROM wikipedia.airlines_and_destinations d
            WHERE d.date IS NOT NULL AND """ + ' AND '.join(conditions) + """
        ),
        origins AS (
            SELECT DISTINCT iata FROM flight_years
        ),
        registered_years AS (
            SELECT DISTINCT l.iata, extract(year FROM l.date)::integer AS year
            FROM wikipedia.links l
            JOIN origins o ON o.iata = l.iata
            WHERE l.date IS NOT NULL
        ),
        missing AS (
            SELECT o.iata, y.year
            FROM origins o
            CROSS JOIN generate_series(2010, :last_year) AS y(year)
            WHERE NOT EXISTS (
                SELECT 1 FROM flight_years f WHERE f.iata = o.iata AND f.year = y.year
            )
            AND NOT EXISTS (
                SELECT 1 FROM registered_years r WHERE r.iata = o.iata AND r.year = y.year
            )
        ),
        articles AS (
            SELECT m.iata,
                coalesce(
                    (SELECT btrim(a.link) FROM flightradar24.airports a
                     WHERE a.iata = m.iata AND btrim(a.link) ~ '^https?://en[.]wikipedia[.]org/(wiki/|w/index[.]php[?])'
                     ORDER BY a.link LIMIT 1),
                    (SELECT btrim(l.link) FROM wikipedia.links l
                     WHERE l.iata = m.iata AND btrim(l.link) ~ '^https?://en[.]wikipedia[.]org/(wiki/|w/index[.]php[?])'
                     ORDER BY l.date DESC NULLS LAST, l.link LIMIT 1)
                ) AS article_link
            FROM (SELECT DISTINCT iata FROM missing) m
        )
        SELECT m.iata, m.year, a.article_link
        FROM missing m JOIN articles a ON a.iata = m.iata
        ORDER BY m.iata, m.year
    """)
    for key in ('airports', 'excluded'):
        if key in params:
            query = query.bindparams(bindparam(key, expanding=True))
    return read_sql(query, params=params)


def restore_unregistered_years(
    airports=None, black_list=None, match_only=False, manual_accept=False,
    include_staged=True,
):
    """Ищет пропущенные годы без записи в links, затем восстанавливает их в Excel.

    match_only возвращает план из БД без открытия Wikipedia.
    Ссылки на сохранённые версии доступны в report['restored'].
    """
    global driver
    missing = _query_unregistered_years(airports, black_list)

    if include_staged and not missing.empty:
        keep = pd.Series(True, index=missing.index)
        for iata, rows in missing.groupby('iata'):
            staged_dates = pd.to_datetime(_read_saved(iata)['date'], errors='raise')
            keep.loc[rows.index] = ~rows['year'].isin(staged_dates.dt.year.dropna())
        missing = missing.loc[keep].reset_index(drop=True)

    if match_only:
        return missing

    report = {key: [] for key in (*REPORT_KEYS, 'no_routes', 'unresolved')}
    owns_driver = False
    try:
        for iata, rows in missing.groupby('iata', sort=False):
            selected = []
            for row in rows.itertuples(index=False):
                try:
                    if pd.isna(row.article_link):
                        print('Не найдена ссылка на статью аэропорта')
                    if driver is None:
                        driver = get_driver()
                        owns_driver = True
                    selected.extend(WikiAirport(iata, driver).find_year_revisions(row.article_link, row.year))
                except Exception as exc:
                    reason = f'{type(exc).__name__}: {exc}'
                    report['errors'].append({'iata': iata, 'year': row.year,
                                             'link': row.article_link, 'reason': reason})
                    print(f'ОШИБКА ПОИСКА: {iata} | {row.year} | {reason}')

            parsed = parse_selected_links({iata: selected}, manual_accept=manual_accept, unregistered=True, register_links=True)
            for key, entries in parsed.items():
                report[key].extend(entries)

            restored_years = {entry['date'].year for entry in parsed['restored']}
            candidate_years = {entry['year'] for entry in selected}
            for year in rows['year']:
                if year not in restored_years:
                    reason = ('Не удалось сохранить маршруты' if year in candidate_years
                              else 'Нет найденных версий')
                    report['unresolved'].append({'iata': iata, 'year': year, 'reason': reason})
                    print(f'НЕ ВОССТАНОВЛЕНО: {iata} | {year} | {reason}')
    finally:
        if owns_driver:
            try:
                driver.quit()
            finally:
                driver = None

    return report
