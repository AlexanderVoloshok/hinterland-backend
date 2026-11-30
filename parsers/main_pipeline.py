import os
from src.config import CONFIG

from parsers.restore_data.years_missed import restore_missing_data, restore_unregistered_years
from parsers.restore_data.low_years import evaluate_data_completeness
from parsers.wikipedia.parse_new_airports import parse_new_airports



#parse_new_airports(('AZA', 'RKV'))

# Посмотреть пропуски без запуска браузера:
#data = restore_missing_data(airports=None, match_only=True)
#print("=======DATA=======")
#print(data)

# Запустить восстановление с подтверждением сохранения
report = restore_missing_data(airports=['LAX', 'PER', 'SYD', 'TSV', 'ONT', 'SNA', 'LGB'],  manual_accept=True)
#for c in report['delete_candidates']:
#    print(c)

# Посмотреть список пропусков без запуска Selenium
#plan = restore_unregistered_years(black_list={"ISL", 'KBP', 'IEV', 'ODS', 'LWO', 'HRK', 'ROV', 'KRR'}, match_only=True)
#print(set(plan['iata'].to_list()))
# Восстановить пропуски для выбранных аэропортов
base_dir = f"{CONFIG.LEGACY_PARSERS_ROOT}/parsers/wikipedia/in progress"
files = [fn.replace(".xlsx", "").replace("_new", "") for fn in os.listdir(base_dir) if fn.endswith(".xlsx")]
#files.append('COV')
#report = restore_unregistered_years(airports=files, black_list={"ISL", 'KBP', 'IEV', 'ODS', 'LWO', 'HRK', 'ROV', 'KRR', 'BER', 'EVN'}, manual_accept=False)

# Поиск провалов на 1–3 года и дополнение JSON без потери прежних записей.
#found = evaluate_data_completeness(city="*", drop_fraction=0.5)