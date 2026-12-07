# Trading bot

Дневной трендовый бот для BTC/EUR и ETH/EUR на бирже Bitvavo.
Сейчас работает в режиме **paper trading** (виртуальные 20 €), каждый день присылает отчёт в Telegram.

## Идея в одном абзаце

Раз в сутки, после закрытия дневной свечи (00:00 UTC), бот смотрит на две скользящие средние цены —
быструю (12 дней) и медленную (26 дней). Быстрая выше медленной → рынок растёт → держим монету.
Ниже → рынок падает → сидим в евро. Всё. 4–6 сделок в год на пару.

Это не «машина для заработка», а способ держать крипту с меньшими просадками: в обвалах бот
уходит в евро, на сильном росте отстаёт от простого «купил и держи».
Подробные результаты проверок — в документе проекта `claude/backtest-results-2026-12.md`.

## Как устроено

```
Bitvavo ──► свечи ──► стратегия ──► движок ──► отчёт
           (ccxt)    (0 или 1)    (сделки,     (Telegram,
                                   комиссии)    журнал)
```

| Папка | Что делает |
|---|---|
| `src/data/` | скачивает свечи с биржи (через библиотеку ccxt) и кеширует в CSV |
| `src/indicators/` | индикаторы: EMA, ATR, ADX, RSI и т. п. — одна реализация каждого |
| `src/strategy/` | стратегии: превращают свечи в «быть в рынке (1) / не быть (0)» |
| `src/backtest/` | движок: исполняет сигналы по цене открытия следующего дня, считает комиссии, сравнивает с «купил и держи»; walk-forward-проверка |
| `src/live/` | paper trading: ежедневный запуск поверх того же движка |
| `src/presentation/` | командная строка (`main.py`) и отправка в Telegram |
| `research/` | скрипты исследований (проверка устойчивости) |
| `config/paper.toml` | настройки paper trading: пары, стратегия, капитал, комиссия |

Paper trading и бэктест используют **один и тот же движок**, поэтому их результаты не могут разойтись.

## Ежедневный запуск

GitHub Actions (`.github/workflows/paper.yml`) запускает бота каждый день в 00:20 UTC.
Состояние хранится в ветке `paper-state`:
- `runs.csv` — журнал запусков (по нему видно, не было ли пропусков),
- `trades.csv` — виртуальные сделки,
- `latest.md` — последний отчёт.

Встроенное расписание GitHub ненадёжно (запуски пропадают), поэтому основной запуск —
внешний будильник [cron-job.org](https://cron-job.org), который вызывает API:

```
POST https://api.github.com/repos/EugeneAlimov/tradinng_bot/actions/workflows/paper.yml/dispatches
Authorization: Bearer <fine-grained token: только этот репозиторий, Actions: read & write>
Accept: application/vnd.github+json
Body: {"ref":"main"}
```

Каждый запуск идемпотентен: если отчёт по этим закрытым свечам уже был, повторный ничего не делает.
Ручной запуск: GitHub → Actions → *Paper trading (daily)* → *Run workflow*
(галочка *force* — прислать отчёт ещё раз). Если запуск упадёт, GitHub пришлёт письмо.

## Команды (на своём компьютере)

```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.lock -r requirements-dev.txt

python main.py fetch --symbol BTC/EUR --timeframe 1d --days 3000      # скачать свечи
python main.py compare --csv data/ohlcv/bitvavo/BTC-EUR_1d.csv         # все стратегии против «держать»
python main.py walkforward --csv data/ohlcv/bitvavo/BTC-EUR_1d.csv --strategy ema_cross
python main.py paper                                                   # один paper-запуск локально
pytest -q                                                              # тесты
```

## Старый код

Всё, что было до чистки (эпоха EXMO: старые движки, API, фронтенд), лежит в ветке
`archive/legacy-final`. Достать файл: `git show archive/legacy-final:путь/к/файлу`.
