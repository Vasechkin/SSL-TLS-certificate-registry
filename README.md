# cert-registry-agent

Локальный ИИ-ассистент для ведения реестра SSL/TLS сертификатов, CSR и закрытых ключей.

Работает полностью офлайн: LLM запускается в [Ollama](https://ollama.com/), анализ криптофайлов — через системный `openssl`, реестр — Excel (`openpyxl`).

---

## Содержание

- [Возможности](#возможности)
- [Архитектура](#архитектура)
- [Требования](#требования)
- [Установка](#установка)
- [Конфигурация](#конфигурация)
- [Быстрый старт](#быстрый-старт)
- [Использование](#использование)
- [Автоматический импорт из `in`](#автоматический-импорт-из-in)
- [Режим `--dry-run`](#режим---dry-run)
- [Инструменты, доступные модели](#инструменты-доступные-модели)
- [Безопасность](#безопасность)
- [Что не должно попадать в Git](#что-не-должно-попадать-в-git)
- [Устранение неполадок](#устранение-неполадок)
- [Расширение](#расширение)
- [Структура проекта](#структура-проекта)
- [Проверочный чек-лист перед первым запуском](#проверочный-чек-лист-перед-первым-запуском)
- [Лицензия](#лицензия)
- [Благодарности](#благодарности)

---

## Возможности

- 🔍 **Анализ сертификатов** X.509 в форматах PEM, DER, `.crt`, `.cer`, `.pem` — извлекает subject, issuer, срок действия, serial, SAN, Basic Constraints, SHA-256 отпечаток.
- 📝 **Анализ CSR** (`.csr`, `.req`) — subject, SAN, проверка подписи.
- 🔑 **Безопасная проверка ключей** — алгоритм (RSA/EC/Ed25519), статус, SHA-256 публичной части. **Содержимое закрытых ключей модели недоступно.**
- 📂 **Поиск файлов** по настроенным каталогам (см. `config.local.yaml`).
- 🧭 **Разрешение относительных путей** через `certificates.roots` — можно писать `IPS/SSL/VISA/foo.pem`, агент сам найдёт файл.
- 📊 **Чтение реестра Excel** — автоопределение строки заголовков, постраничная выборка.
- ✏️ **Изменение реестра** — точечное обновление ячеек и добавление строк.
- 🧠 **Естественный язык** — все операции вызываются фразами на русском: «разбери сертификат…», «найди в папке…», «обнови ячейку…».
- 🛡 **Режим `--dry-run`** — прогон без записи на диск.
- 🔧 **Вынесенная конфигурация** — все приватные пути (реестр, каталоги с сертификатами) хранятся в отдельном файле `config.local.yaml`, который не попадает в Git.
- 📥 **Автоматический импорт** — извлекает сертификаты, CSR и ключи из файлов в `in`, безопасно именует и раскладывает их, затем обновляет Excel-реестр.
- ♻️ **Учёт продлений** — новый сертификат заменяет в реестре истёкшие записи с тем же CN; действующие параллельные сертификаты сохраняются.

---

## Архитектура

```
       ┌────────────────┐
       │  Пользователь  │
       └───────┬────────┘
               │  запрос на русском
               ▼
       ┌────────────────────────┐        ┌──────────────────┐
       │  LangGraph ReAct Agent │◀──────▶│ config.local.yaml │
       └───────────┬────────────┘        │  (не в Git)      │
                   │  tool calling        └──────────────────┘
        ┌──────────┼───────────┬────────────┬─────────────┐
        ▼          ▼           ▼            ▼             ▼
   parse_cert  parse_csr  parse_key  find_files  read_registry
        │          │           │            │             │
        └──────────┴───────────┴────────────┴─────────────┘
                   │
        ┌──────────┴──────────┐
        ▼                     ▼
   openssl (subprocess)   openpyxl (Excel)
                   ▲
                   │  ChatOllama → http://localhost:11434
        ┌──────────┴──────────┐
        │  Ollama + LLM       │
        │  (t-lite-it-2.1…)   │
        └─────────────────────┘
```

---

## Требования

| Компонент | Версия | Примечание |
|---|---|---|
| Python | **≥ 3.10** | Скрипт использует `list[str]`, `dict \| None`. **Python 3.9 не подойдёт** — см. раздел «Устранение неполадок». |
| `openssl` | любая современная | Должен быть в `PATH` |
| [Ollama](https://ollama.com/download) | ≥ 0.3 | Запущен локально |
| ОС | Linux / macOS / Windows (WSL) | Проверено на Linux/macOS |

---

## Установка

### 1. Установить Ollama и скачать модель

```bash
# Linux / macOS
curl -fsSL https://ollama.com/install.sh | sh

# Запустить сервер (обычно стартует как сервис автоматически)
ollama serve &

# Скачать рекомендуемую модель (полное имя!)
ollama pull t-tech/T-lite-it-2.1:q4_K_M

# Проверить, что модель загружена и умеет вызывать инструменты
ollama list
ollama show t-tech/T-lite-it-2.1:q4_K_M | grep capabilities
# В выводе должно быть: capabilities: tools
```

> ⚠️ **Имя модели.** В реестре Ollama модель называется **`t-tech/T-lite-it-2.1:q4_K_M`** (или `:q8_0`), а не `t-lite-it-2.1`. Именно поэтому скрипт получает ошибку `model 't-lite-it-2.1' not found`. Используйте полное имя при загрузке и в конфиге.

> **Какие модели подходят.** Нужна поддержка **tool calling**. Хорошо работают:
> `t-tech/T-lite-it-2.1:q4_K_M`, `t-tech/T-lite-it-2.1:q8_0`, `qwen2.5:7b`, `qwen2.5:14b`, `llama3.1:8b`, `mistral-nemo`.
>
> Проверка поддержки инструментов для любой модели:
> ```bash
> ollama show <model> | grep capabilities
> ```

### 2. Клонировать репозиторий

```bash
git clone <repo-url> cert-registry-agent
cd cert-registry-agent
```

### 3. Установить Python 3.10+

```bash
python3 --version
# Python 3.10.x или выше
```

Если версия ниже — установите свежий Python:

```bash
# macOS (Homebrew)
brew install python@3.12

# Debian/Ubuntu
sudo apt update && sudo apt install -y python3.12 python3.12-venv python3-pip

# Fedora
sudo dnf install -y python3.12 python3-pip
```

### 4. Создать виртуальное окружение

```bash
python3.12 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate

python --version
# Python 3.12.x
```

### 5. Установить Python-зависимости

```bash
pip install --upgrade pip
pip install langchain-ollama langchain-core langgraph openpyxl pyyaml
# опционально — чтобы использовать новый API create_agent без deprecated-пути:
pip install langchain
```

Если вы завели `requirements.txt`, можно установить зависимости через него:

```bash
pip install -r requirements.txt
```

Пример содержимого `requirements.txt`:
```
langchain-ollama>=0.2.0
langchain-core>=0.3.0
langgraph>=0.2.0
openpyxl>=3.1.0
PyYAML>=6.0
langchain>=0.3.0     # опционально, см. комментарий ниже
```

> **Про `langchain`.** Раньше ReAct-агент собирался через
> `langgraph.prebuilt.create_react_agent`. В LangGraph V1 этот модуль
> помечен как deprecated — предупреждение видно в консоли:
> `LangGraphDeprecatedSinceV10: create_react_agent has been moved to langchain.agents`.
> Скрипт автоматически использует новый API, если установлен пакет `langchain`;
> без него работает fallback с подавлением предупреждения. Ставить `langchain`
> не обязательно — это только для «чистого» пути.

### 6. Проверить, что `openssl` доступен

```bash
openssl version
# OpenSSL 3.x.x ...
```

Если команды нет — установите:

```bash
sudo apt install openssl        # Debian/Ubuntu
brew install openssl            # macOS
```

### 7. Создать локальный конфиг

```bash
cp config.example.yaml config.local.yaml
$EDITOR config.local.yaml
```

Подробности — в разделе [Конфигурация](#конфигурация).

---

## Конфигурация

Все приватные параметры — пути к реестру и к каталогам с сертификатами —
вынесены в отдельный файл **`config.local.yaml`**. Он перечислен в `.gitignore`
и **не попадает в репозиторий**. В Git хранится только шаблон
**`config.example.yaml`** без реальных путей.

### Порядок поиска конфиг-файла

Скрипт ищет `config.local.yaml` в следующем порядке (первый найденный
используется):

1. Путь из `--config PATH` (CLI)
2. Путь из переменной `REGISTRY_CONFIG`
3. `./config.local.yaml` (в текущем каталоге)
4. `./config.local.yml`
5. `~/.config/cert-registry-agent/config.yaml`
6. `~/.cert-registry-agent.yaml`

### Приоритет настроек

```
CLI-флаги  >  env-переменные  >  config.local.yaml  >  встроенные значения
```

| Что задаём | CLI | env | config.local.yaml |
|---|---|---|---|
| Модель | `--model` | `REGISTRY_MODEL` | `ollama.model` |
| Адрес Ollama | `--base-url` | `OLLAMA_HOST` | `ollama.base_url` |
| Путь к реестру | `--registry` | — | `registry.path` |
| Лист реестра | `--sheet` | — | `registry.sheet` |
| dry-run | `--dry-run` / `--no-dry-run` | — | `agent.dry_run` |
| Путь к конфигу | `--config` | `REGISTRY_CONFIG` | — |

### Структура `config.local.yaml`

```yaml
# Реестр — полный путь к Excel-файлу и лист по умолчанию
registry:
  path: /ABSOLUTE/PATH/TO/IPS_requests_and_certificates.xlsx
  sheet: Реестр

# Каталоги, где лежат сертификаты, ключи и CSR.
# Агент ищет во всех перечисленных (рекурсивно) и разрешает
# относительные пути из запросов.
certificates:
  roots:
    - /ABSOLUTE/PATH/TO/IPS
    - /ABSOLUTE/PATH/TO/csr_req

# Параметры Ollama
ollama:
  model: t-tech/T-lite-it-2.1:q8_0
  base_url: http://localhost:11434
  temperature: 0.0
  num_ctx: 8192

# Поведение агента
agent:
  dry_run: false
  max_rows_in_registry_read: 30

# Пакетный импорт новых криптоматериалов
inbox:
  path: /ABSOLUTE/PATH/TO/in
  processed: /ABSOLUTE/PATH/TO/in/processed
  failed: /ABSOLUTE/PATH/TO/in/failed
  max_file_bytes: 20971520
  destinations:
    certificate: /ABSOLUTE/PATH/TO/IPS/SSL
    csr: /ABSOLUTE/PATH/TO/csr_req
    key: /ABSOLUTE/PATH/TO/csr_req
```

### Как разрешаются относительные пути

Если пользователь пишет `IPS/SSL/VISA/foo.pem`, инструменты `parse_*`
пробуют найти файл в следующем порядке:

1. Как есть (относительно текущего рабочего каталога).
2. `root / path` для каждого `certificates.roots`.
3. Отбросить первый компонент пути, если он совпадает с `basename(root)`:
   для root `/Users/.../Documents/IPS` и пути `IPS/SSL/...` получается
   `/Users/.../Documents/IPS/SSL/...`.
4. `root.parent / path` — на случай, если root настроен как `.../IPS`,
   а в реестре путь тоже начинается с `IPS/`.

Это позволяет использовать в запросах те же относительные пути, что
записаны в Excel-реестре, — без ручной склейки.

### Просмотр текущей конфигурации

```bash
python cert_registry_agent.py --print-config
```

Пример вывода:

```
── Конфигурация ──────────────────────────────────────────────
  Реестр:      /ABSOLUTE/PATH/TO/IPS_requests_and_certificates.xlsx
  Лист:        Реестр
  Roots (2):
    - /ABSOLUTE/PATH/TO/IPS
    - /ABSOLUTE/PATH/TO/csr_req
  Модель:      t-tech/T-lite-it-2.1:q8_0
  Ollama:      http://localhost:11434
  dry_run:     False
──────────────────────────────────────────────────────────────
```

### Использование альтернативного конфига

```bash
python cert_registry_agent.py --config /path/to/other-config.yaml "..."
# или
export REGISTRY_CONFIG=/path/to/other-config.yaml
python cert_registry_agent.py "..."
```

---

## Быстрый старт

Разовый запрос — разобрать сертификат и вывести ключевые поля:

```bash
python cert_registry_agent.py \
  "Разбери сертификат IPS/SSL/VISA/KZ_20241018/Visa Secure 3DS Server Client_10089467 20241018EMVCE05.pem"
```

Пути к реестру и каталогам с сертификатами берутся из `config.local.yaml`.
Если пользователь указал **относительный путь** — инструмент `parse_certificate`
сам разрешит его через `certificates.roots`.

Интерактивный режим:

```bash
python cert_registry_agent.py
>>> Найди все сертификаты с окончанием до 2027-01-01
>>> Обнови в реестре строку 30, колонку H — поставь '31–90 дней'
```

---

## Использование

### Синтаксис

```
python cert_registry_agent.py [опции] [запрос...]
```

| Опция | По умолчанию | Описание |
|---|---|---|
| `--config` | из `REGISTRY_CONFIG` или `config.local.yaml` | Путь к YAML-конфигу |
| `--model` | из конфига | Имя модели в Ollama |
| `--base-url` | из конфига | Адрес Ollama |
| `--registry` | из конфига | Путь к Excel-реестру |
| `--sheet` | из конфига | Имя листа |
| `--dry-run` | из конфига | Не сохранять изменения |
| `--no-dry-run` | — | Принудительно выключить dry-run |
| `--stream` | выкл. | Печатать шаги агента |
| `--print-config` | — | Показать конфигурацию и выйти |
| `--process-inbox` | — | Один раз обработать входящую папку |
| `--watch-inbox` | — | Постоянно следить за входящей папкой |
| `--watch-interval` | `10` | Интервал наблюдения в секундах |
| `query` | — | Запрос одной строкой. Если не задан — интерактивный режим |

### Сценарии

#### Анализ сертификата (путь разрешается через config)

```bash
python cert_registry_agent.py \
  "Разбери сертификат IPS/SSL/VISA/KZ_20241018/Visa Secure 3DS Server Client_10089467 20241018EMVCE05.pem"
```

#### Массовая проверка

```bash
python cert_registry_agent.py \
  "Найди все .cer-файлы во всех каталогах из конфига, разбери каждый и составь таблицу: CN, дата окончания, дней осталось"
```

Если каталог не указан — `find_files` сам обойдёт все `certificates.roots`.

#### Сверка CSR ↔ ключ ↔ сертификат

```bash
python cert_registry_agent.py \
  "Сравни SHA-256 публичной части у csr_req/АО_ТКП_20260707/app.tch.ru/app.tch.ru.csr, \
   csr_req/АО_ТКП_20260707/app.tch.ru/app.tch.ru.key и \
   csr_req/АО_ТКП_20260707/app.tch.ru/app.tch.ru.cer — совпадают ли?"
```

#### Обновление реестра (сначала dry-run)

```bash
python cert_registry_agent.py --dry-run \
  "В строке 30 замени колонку H на '31–90 дней', а колонку N на 'Обновлён: сегодня'"
```

Проверьте вывод. Если всё верно — уберите `--dry-run`:

```bash
python cert_registry_agent.py \
  "В строке 30 замени колонку H на '31–90 дней'"
```

#### Добавление новой записи

```bash
python cert_registry_agent.py --dry-run \
  "Добавь в лист Реестр новую строку со значениями: \
   164, 'VISA', 'PROD', 'Server', 'Сертификат + запрос', 'Полный комплект', \
   'new.example.com', 'IPS LLC'"
```

## Автоматический импорт из `in`

Положите во входящую папку отдельный сертификат, CSR, ключ, смешанный PEM-файл
или ZIP-архив. Один файл может содержать сразу несколько PEM-блоков.

Сначала выполните безопасную проверку:

```bash
python cert_registry_agent.py --dry-run --process-inbox
```

Для реального импорта:

```bash
python cert_registry_agent.py --process-inbox
```

Для постоянного наблюдения за папкой (по умолчанию раз в 10 секунд):

```bash
python cert_registry_agent.py --watch-inbox --watch-interval 10
```

Конвейер работает так:

1. Ищет новые обычные файлы непосредственно в `inbox.path`.
2. Извлекает PEM-блоки из обычных файлов и ZIP-архивов. DER-файлы также
   распознаются целиком через `openssl`. Файл цепочки из нескольких
   сертификатов сохраняется одним файлом.
3. Проверяет материал через `openssl` и вычисляет SHA-256 открытого ключа.
   Содержимое закрытого ключа модели не передаётся.
4. Передаёт локальной модели только безопасные метаданные. Модель предлагает
   категорию, контур, назначение, имя файла и подкаталог. Имена нормализуются,
   а выход за настроенные корни блокируется.
5. Связывает сертификат, CSR и ключ по SHA-256 открытой части, присоединяет
   цепочку по связям issuer/subject и сохраняет весь пакет рядом с предыдущей
   версией того же CN. К именам добавляется дата окончания сертификата.
6. Успешный исходник перемещает в `processed`, нераспознанный — в `failed`.

Повторный импорт того же сертификата не создаёт новую строку: к существующей
записи добавляется новый путь. Сертификат с новым отпечатком и известным CN
считается продлением. После успешного добавления нового сертификата истёкшие
строки с тем же CN удаляются. Другие действующие сертификаты не затрагиваются.

`--dry-run` не создаёт выходные файлы, не меняет Excel и не перемещает исходники.
Максимальный размер одного файла или распакованного ZIP задаётся параметром
`inbox.max_file_bytes`.

---

## Режим `--dry-run`

**`dry_run` — это режим «холостого прогона».** Агент выполняет все шаги:
читает файлы, разбирает сертификаты, находит нужные строки в реестре, но
**не сохраняет изменения в Excel**.

### Что происходит в режиме `dry_run`

Когда вы просите агента «замени в строке 30 колонку H», он:

1. Прочитает реестр через `read_registry` — определит, что в строке 30
   действительно есть колонка H.
2. Вызовет `update_registry_cell`. Инструмент, увидев `DRY_RUN=True`,
   **не откроет Excel на запись**, а вернёт вот такой ответ:

   ```json
   {"dry_run": true, "would_set": "Реестр!H30 = '31–90 дней'"}
   ```

3. Покажет вам этот ответ как «что собирается сделать».

Файл `IPS_requests_and_certificates.xlsx` при этом **не открывается на запись**
и не меняется. `openpyxl.load_workbook()` вызывается только для чтения (в
`read_registry`), а `wb.save()` не вызывается вообще.

Аналогично `add_registry_row` в режиме `dry_run` вернёт
`{"dry_run": true, "would_append_to": "Реестр", "values": [...]}` и ничего
не запишет.

### Что **работает** в режиме `dry_run`

- ✅ `parse_certificate`, `parse_csr`, `parse_private_key` — читают и разбирают файлы;
- ✅ `find_files`, `find_registry_files` — ищут;
- ✅ `resolve_path`, `list_certificate_roots` — разрешают пути;
- ✅ `read_registry` — читает Excel и возвращает данные.

### Что **не работает** в режиме `dry_run`

- ❌ `update_registry_cell` — возвращает `would_set`, не пишет;
- ❌ `add_registry_row` — возвращает `would_append_to`, не пишет.

### Как включить и выключить

| Источник | Значение | Как |
|---|---|---|
| CLI-флаг (включить) | `--dry-run` | `python cert_registry_agent.py --dry-run "..."` |
| CLI-флаг (выключить) | `--no-dry-run` | Принудительно выключает, даже если в конфиге `true` |
| `config.local.yaml` | `agent.dry_run: true` | Применяется по умолчанию для всех запусков |
| Приоритет | CLI > config | `--no-dry-run` перекрывает `agent.dry_run: true` |

Пример `config.local.yaml` с включённым dry-run по умолчанию:

```yaml
agent:
  dry_run: true
  max_rows_in_registry_read: 30
```

При запуске в консоль выводится напоминание:

```
⚠  Режим dry-run: изменения в реестр сохраняться НЕ будут.
```

### Рекомендуемый workflow

1. **Первый запуск — всегда `--dry-run`.** Убедитесь, что агент понял задачу
   правильно и нашёл нужные строки.
2. **Проверьте вывод.** Номера строк, колонки, значения должны совпадать
   с ожиданием. Если нет — уточните формулировку или путь.
3. **Запустите повторно без `--dry-run`** — если вывод dry-run вас устроил.
4. **Перед самым первым реальным запуском** сделайте резервную копию файла
   реестра (см. раздел «Безопасность»).

### Зачем это нужно

- **Защита от ошибок модели.** LLM может неверно определить номер строки
  или колонки. `dry-run` даёт возможность это заметить до записи.
- **Безопасный рефакторинг.** При изменении системного промпта или логики
  инструментов — прогоните серию тестовых запросов в `dry-run`, чтобы
  убедиться, что поведение не поменялось неожиданно.
- **Демонстрации и обучение.** Можно показать, как работает агент, ничего
  не меняя в боевом реестре.
- **Работа с копией реестра.** Удобно проверить гипотезу «что будет, если…»
  без создания отдельной копии файла.

---

## Инструменты, доступные модели

| Инструмент | Что делает | Уважает `dry_run`? |
|---|---|---|
| `parse_certificate(path)` | Разбирает X.509 сертификат (PEM/DER). Путь разрешается через roots | — (чтение) |
| `parse_csr(path)` | Разбирает CSR (PKCS#10). Путь разрешается через roots | — (чтение) |
| `parse_private_key(path)` | Алгоритм, статус, SHA-256 публичной части. Путь разрешается через roots | — (чтение) |
| `resolve_path(path)` | Разрешает относительный путь через `certificates.roots` | — (чтение) |
| `list_certificate_roots()` | Показывает пути из конфига | — (чтение) |
| `find_files(dir, extensions)` | Поиск. Если `dir` пуст — обходит все roots | — (чтение) |
| `find_registry_files(dir)` | Ищет `.xlsx`. Если `dir` пуст — обходит все roots | — (чтение) |
| `read_registry(path, sheet, max_rows)` | Читает лист Excel | — (чтение) |
| `update_registry_cell(...)` | Меняет одну ячейку | ✅ **да** |
| `add_registry_row(...)` | Добавляет строку в конец листа | ✅ **да** |

---

## Безопасность

1. **Закрытые ключи не попадают в LLM.** `parse_private_key` вызывает только
   `openssl pkey -check` и `openssl pkey -pubout`, извлекая исключительно
   метаданные и SHA-256 публичной части. Приватный материал остаётся в
   процессе `openssl`.

2. **Приватные пути — в `config.local.yaml`.** Реальный путь к реестру и к
   каталогам с сертификатами не хранится ни в коде, ни в README, ни в
   шаблоне конфига. `config.local.yaml` перечислен в `.gitignore`.

3. **Запись в реестр контролируется `--dry-run`.** Перед первым изменением
   боевого файла обязательно прогоните команду с `--dry-run`.

4. **Резервные копии.** `openpyxl` сохраняет файл «на месте». Перед первым
   реальным запуском сделайте копию:

   ```bash
   cp IPS_requests_and_certificates.xlsx IPS_requests_and_certificates.xlsx.bak
   ```

5. **Права доступа.** Запускайте агента под пользователем с минимально
   необходимыми правами на файлы реестра и каталоги с сертификатами.

6. **Сетевой доступ.** Ollama по умолчанию слушает `127.0.0.1:11434`.
   Не выставляйте его в публичную сеть без аутентификации.

---

## Что не должно попадать в Git

Этот раздел — обязателен к прочтению перед первым `git push`, особенно если
репозиторий **публичный** или планируется таковым. В каталоге проекта лежат
файлы, которые нельзя показывать никому за пределами вашей инфраструктуры:
закрытые ключи, сертификаты, CSR и реестр с PII и именами внутренних хостов.

### Классификация данных

| Категория | Примеры | Почему нельзя в Git |
|---|---|---|
| **Локальный конфиг** | `config.local.yaml`, `config.local.yml`, `config.local.json`, `*.local.toml` | Содержит полные пути к реестру и каталогам с сертификатами, имена внутренних хостов |
| **Закрытые ключи** | `*.key`, `*_private.pem`, `id_rsa`, `*.p12`, `*.pfx` | Компрометация = подделка подписи, MITM, расшифровка трафика |
| **Сертификаты и CSR** | `*.crt`, `*.cer`, `*.pem`, `*.csr`, `*.req`, `*.p7b` | Раскрывают CN, SAN, внутренние домены, имена организаций, ИНН |
| **Реестр (Excel)** | `*.xlsx`, `*.xls`, `*.csv` | Содержит ФИО сотрудников, e-mail, ИНН, адреса, серийные номера — PII и карта инфраструктуры |
| **Рабочие каталоги** | `IPS/`, `csr_req/`, `certs/`, `keys/` | Те же ключи и сертификаты в виде дерева |
| **Архивы** | `*.zip`, `*.rar`, `*.7z`, `*.tar.gz` | Могут содержать всё вышеперечисленное |
| **Окружения Python** | `.venv/`, `.venv-*/`, `__pycache__/` | Мусор, воспроизводится из `requirements.txt` |
| **Бэкапы реестра** | `*.xlsx.bak`, `~$*.xlsx` | Копии того же самого реестра |
| **Кэш моделей Ollama** | `*.gguf`, `*.ggml`, `.ollama/` | Гигабайты, легко скачиваются заново |

### Что должно попасть в Git

| Файл | Попадёт? | Почему |
|---|---|---|
| `cert_registry_agent.py` | ✅ да | Исходник — явно разрешён в блоке «Исключения» `.gitignore` |
| `README.md` | ✅ да | Явно разрешён |
| `.gitignore` | ✅ да | Явно разрешён |
| `requirements.txt` | ✅ да, если создан | Файл зависимостей проекта |
| `config.example.yaml` | ✅ да | Явно разрешён (шаблон без приватных путей) |
| `.gitattributes` | ✅ да | Явно разрешён |
| `.pre-commit-config.yaml` | ✅ да | Явно разрешён (по желанию) |
| `LLM.md` | ✅ да | Рабочие заметки проекта, уже отслеживаются Git |
| `config.local.yaml` | ❌ **нет** | Содержит реальные пути — **главная причина** этого раздела |
| `.venv/`, `.venv-new/` | ❌ нет | Виртуальные окружения не нужны в Git |
| `IPS_requests_and_certificates.xlsx` | ❌ нет | `*.xlsx` в списке игнорируемых — реестр содержит PII |
| `IPS/`, `csr_req/` | ❌ нет | Каталоги с приватными ключами и сертификатами |
| `*.key`, `*.pem`, `*.crt`, `*.csr` | ❌ нет | Криптоматериалы |

### Файл `.gitignore`

В корне проекта уже есть `.gitignore`; он должен содержать правила такого типа:

```gitignore
# ─────────────────────────────────────────────────────────────────────────────
# Python
# ─────────────────────────────────────────────────────────────────────────────
__pycache__/
*.py[cod]
*$py.class
*.so
.Python
build/
develop-eggs/
dist/
downloads/
eggs/
.eggs/
lib/
lib64/
parts/
sdist/
var/
wheels/
share/python-wheels/
*.egg-info/
.installed.cfg
*.egg
MANIFEST

# ─────────────────────────────────────────────────────────────────────────────
# Виртуальные окружения
# ─────────────────────────────────────────────────────────────────────────────
.venv/
.venv-*/
venv/
env/
ENV/
.python-version
.conda/

# ─────────────────────────────────────────────────────────────────────────────
# Тестирование и покрытие
# ─────────────────────────────────────────────────────────────────────────────
.pytest_cache/
.tox/
.nox/
.coverage
.coverage.*
htmlcov/
nosetests.xml
coverage.xml
*.cover

# ─────────────────────────────────────────────────────────────────────────────
# Jupyter / IPython
# ─────────────────────────────────────────────────────────────────────────────
.ipynb_checkpoints/
profile_default/

# ─────────────────────────────────────────────────────────────────────────────
# Инструменты разработки
# ─────────────────────────────────────────────────────────────────────────────
.mypy_cache/
.dmypy.json
dmypy.json
.ruff_cache/
.pytype/
.cache/

# ─────────────────────────────────────────────────────────────────────────────
# Переменные окружения и секреты
# ─────────────────────────────────────────────────────────────────────────────
.env
.env.*
!.env.example
*.pem
*.key
*.pfx
*.p12
*.jks
secrets/
credentials/
*.token

# ─────────────────────────────────────────────────────────────────────────────
# ⚠️  ЛОКАЛЬНАЯ КОНФИГУРАЦИЯ — НЕ В GIT (содержит приватные пути)
# ─────────────────────────────────────────────────────────────────────────────
config.local.yaml
config.local.yml
config.local.json
config.local.toml
*.local.toml
registry.local.xlsx

# Шаблон — коммитим явно
!config.example.yaml
!config.example.yml
!config.example.json

# ─────────────────────────────────────────────────────────────────────────────
# ⚠️  КРИПТОГРАФИЧЕСКИЕ МАТЕРИАЛЫ — НИКОГДА НЕ В GIT
# ─────────────────────────────────────────────────────────────────────────────
*.key
*.KEY
*_key.pem
*_private.pem
*private*.pem
*private*.key
*no-pass*.key
*.enc.key
id_rsa
id_ecdsa
id_ed25519
*.ppk
*.csr
*.req
*.crt
*.cer
*.pem
*.der
*.p7b
*.p7c
*.p12
*.pfx
*.jks
*.keystore
*.truststore
*.gost
*.gostkey
*.zip
*.rar
*.7z
*.tar
*.tar.gz
*.tgz
*.gz
*.bz2
*.xz

# ─────────────────────────────────────────────────────────────────────────────
# ⚠️  РЕЕСТР И РАБОЧИЕ ДАННЫЕ — НЕ В GIT
# ─────────────────────────────────────────────────────────────────────────────
*.xlsx
*.xls
*.xlsm
*.xlsb
*.ods
*.csv
*.tsv
!example*.csv
!sample*.csv
*.xlsx.bak
*.xls.bak
*.~lock.*
~$*.xlsx
~$*.xls

# Каталоги с реальными криптофайлами
IPS/
csr_req/
certs/
certificates/
keys/
registry/
data/
private/
!data/.gitkeep
!certs/.gitkeep

# Дублирующее дерево каталогов из сводной таблицы
Все файлы/
Не распознано/

# ─────────────────────────────────────────────────────────────────────────────
# Рабочие заметки и черновики (по желанию)
# ─────────────────────────────────────────────────────────────────────────────
# LLM.md
# *.local.md
# scratch/
# notes/
# TODO.local
# sandbox/

# ─────────────────────────────────────────────────────────────────────────────
# Логи и отчёты
# ─────────────────────────────────────────────────────────────────────────────
*.log
logs/
*.out
*.err
reports/
!reports/.gitkeep
tmp/
temp/
.tmp/

# ─────────────────────────────────────────────────────────────────────────────
# macOS
# ─────────────────────────────────────────────────────────────────────────────
.DS_Store
.DS_Store?
._*
.Spotlight-V100
.Trashes
.AppleDouble
.LSOverride
Icon?
.fseventsd
.TemporaryItems
.VolumeIcon.icns
.com.apple.timemachine.donotpresent

# ─────────────────────────────────────────────────────────────────────────────
# Linux
# ─────────────────────────────────────────────────────────────────────────────
*~
.fuse_hidden*
.directory
.Trash-*
.nfs*

# ─────────────────────────────────────────────────────────────────────────────
# Windows
# ─────────────────────────────────────────────────────────────────────────────
Thumbs.db
Thumbs.db:encryptable
ehthumbs.db
ehthumbs_vista.db
Desktop.ini
$RECYCLE.BIN/
*.lnk

# ─────────────────────────────────────────────────────────────────────────────
# Редакторы и IDE
# ─────────────────────────────────────────────────────────────────────────────
.vscode/
!.vscode/settings.example.json
!.vscode/extensions.example.json
.idea/
*.iml
*.ipr
*.iws
out/
*.swp
*.swo
*.swn
.netrwhist
Session.vim
*~
\#*\#
.\#*
*.sublime-project
*.sublime-workspace
.zed/

# ─────────────────────────────────────────────────────────────────────────────
# Yandex.Disk / облачные синхронизации
# ─────────────────────────────────────────────────────────────────────────────
*.yandexdisk
.yandex*
!/.yandexignore

# ─────────────────────────────────────────────────────────────────────────────
# Ollama / кэш моделей
# ─────────────────────────────────────────────────────────────────────────────
.ollama/
ollama-models/
*.gguf
*.ggml
*.bin

# ─────────────────────────────────────────────────────────────────────────────
# LangChain / LangSmith
# ─────────────────────────────────────────────────────────────────────────────
.langchain/
.langsmith/
.langgraph/

# ─────────────────────────────────────────────────────────────────────────────
# Docker / контейнеры
# ─────────────────────────────────────────────────────────────────────────────
.docker/
docker-compose.override.yml
*.pid
*.seed

# ─────────────────────────────────────────────────────────────────────────────
# Исключения: то, что ХОТИМ видеть в репозитории
# ─────────────────────────────────────────────────────────────────────────────
!.gitignore
!.gitattributes
!README.md
!LICENSE
!requirements.txt
!pyproject.toml
!setup.py
!setup.cfg
!Makefile
!Dockerfile
!docker-compose.yml
!*.example
!*.sample
!.env.example
!cert_registry_agent.py
!config.example.yaml
!config.example.yml
```

### Как применить `.gitignore`

**1. Сохраните файл в корень проекта.**

**2. Если что-то уже попало в индекс Git — уберите его из отслеживания.**
`.gitignore` **не влияет** на файлы, которые уже добавлены в Git.

```bash
git ls-files

git rm -r --cached .
git add .
git commit -m "chore: вынести приватные пути в config.local.yaml, добавить .gitignore"
```

**3. Проверьте результат.**

```bash
git status

git ls-files | grep -Ei '(config\.local|\.(key|pem|crt|cer|csr|xlsx)$)' \
  && echo "⚠️  НАЙДЕНЫ СЕКРЕТЫ!" \
  || echo "✅ чисто"

git status --ignored
```

### Если секрет уже попал в историю коммитов

1. **Отозвать и перевыпустить** скомпрометированные ключи и сертификаты.
2. **Переписать историю** через `git filter-repo`:

   ```bash
   brew install git-filter-repo
   git filter-repo --path config.local.yaml --invert-paths
   git filter-repo --path-glob '*.key'        --invert-paths
   git filter-repo --path-glob '*.pem'        --invert-paths
   git filter-repo --path-glob '*.crt'        --invert-paths
   git filter-repo --path-glob '*.csr'        --invert-paths
   git filter-repo --path-glob '*.xlsx'       --invert-paths
   ```

3. **Force-push** во все ветки:

   ```bash
   git push --force --all
   git push --force --tags
   ```

4. **Попросить коллег переклонировать** репозиторий. Их локальные копии
   всё ещё содержат старую историю.

### Опционально: `.gitattributes`

```gitattributes
*.xlsx   binary
*.xls    binary
*.pem    binary
*.key    binary
*.crt    binary
*.cer    binary
*.csr    binary
*.p12    binary
*.pfx    binary
*.p7b    binary
*.zip    binary
*.rar    binary

*.py     text eol=lf
*.md     text eol=lf
*.txt    text eol=lf
*.json   text eol=lf
*.yaml   text eol=lf
*.yml    text eol=lf

*.py     working-tree-encoding=UTF-8
```

### Опционально: pre-commit-хук для блокировки утечек

```yaml
# .pre-commit-config.yaml
repos:
  - repo: https://github.com/gitleaks/gitleaks
    rev: v8.18.0
    hooks:
      - id: gitleaks
```

Установка:

```bash
pip install pre-commit
pre-commit install
pre-commit run --all-files
```

### Чек-лист перед публикацией репозитория

- [ ] `config.local.yaml` создан, содержит ваши пути и **не закоммичен**
- [ ] `config.example.yaml` закоммичен и содержит только плейсхолдеры
- [ ] `.gitignore` проверен и закоммичен
- [ ] `git ls-files` не содержит `config.local.*`, `*.key`, `*.pem`, `*.crt`, `*.csr`, `*.xlsx`
- [ ] `git log --all --full-history` не находит криптоматериалов и реестра
- [ ] Все ключи и сертификаты, которые могли утечь, отозваны и перевыпущены
- [ ] Ollama не выставлен в публичную сеть (`ss -tlnp | grep 11434`)
- [ ] В `README.md` и примерах нет реальных путей с именами внутренних хостов
- [ ] Установлен pre-commit-хук (`gitleaks` / `trufflehog`)

---

## Устранение неполадок

### ❌ `zsh: command not found: python`

В macOS/Linux команда `python` часто отсутствует — есть только `python3`.

```bash
# Вариант 1 — использовать python3
python3 cert_registry_agent.py ...

# Вариант 2 — venv (рекомендуется)
python3.12 -m venv .venv
source .venv/bin/activate
python --version         # Python 3.12.x

# Вариант 3 — алиас в ~/.zshrc
echo 'alias python=python3' >> ~/.zshrc
echo 'alias pip=pip3'       >> ~/.zshrc
source ~/.zshrc
```

### ❌ `ollama._types.ResponseError: model 't-lite-it-2.1' not found (status code: 404)`

Причина — в реестре Ollama модель называется **`t-tech/T-lite-it-2.1:q8_0`**
или `:q4_K_M`. Короткое имя `t-lite-it-2.1` не найдётся.

```bash
ollama pull t-tech/T-lite-it-2.1:q8_0
ollama list
ollama show t-tech/T-lite-it-2.1:q8_0 | grep capabilities
```

Затем проверьте `ollama.model` в `config.local.yaml`:

```yaml
ollama:
  model: t-tech/T-lite-it-2.1:q8_0
```

Или переопределите на один запуск:

```bash
python cert_registry_agent.py --model t-tech/T-lite-it-2.1:q8_0 "..."
```

### ⚠️ `LangGraphDeprecatedSinceV10: create_react_agent has been moved to langchain.agents`

Это **предупреждение**, не ошибка. Работе не мешает. Скрипт автоматически
использует новый API, если установлен пакет `langchain`. Если хотите убрать
предупреждение полностью:

```bash
pip install langchain
```

Без него скрипт работает через fallback, а предупреждение подавляется
внутри `_make_agent()`.

### ❌ `file not found: IPS/SSL/...` при относительном пути

Начиная с версии с `_resolve_crypto_path()` инструмент `parse_certificate`
сам разрешает относительные пути через `certificates.roots` из конфига.
Если файл всё ещё не найден — проверьте:

```bash
# Существует ли файл физически
ls -la /ABSOLUTE/PATH/TO/IPS/SSL/VISA/...

# Что именно настроено в конфиге
python cert_registry_agent.py --print-config
```

В ответе об ошибке инструмент возвращает `searched_in_roots` — список
каталогов, где он искал. Если нужного каталога там нет — добавьте его в
`certificates.roots`.

### ❌ `certificates.roots пуст в config.local.yaml`

Инструмент `find_files` вызван без `directory`, но в конфиге не заданы
`certificates.roots`. Добавьте:

```yaml
certificates:
  roots:
    - /ABSOLUTE/PATH/TO/IPS
    - /ABSOLUTE/PATH/TO/csr_req
```

### ❌ `TypeError: 'type' object is not subscriptable` / ошибки аннотаций

Причина — **Python 3.9**. Скрипт требует Python 3.10+.

```bash
python --version
```

Пересоздайте venv:

```bash
brew install python@3.12              # macOS
python3.12 -m venv .venv-new
source .venv-new/bin/activate
pip install --upgrade pip
pip install langchain-ollama langchain-core langgraph openpyxl pyyaml
python --version                      # 3.12.x
```

### ❌ `Connection refused` при обращении к Ollama

```bash
curl http://localhost:11434/api/tags
ollama serve
```

Если Ollama на другой машине — задайте `ollama.base_url` в конфиге или
`OLLAMA_HOST`.

### ⚠️ `NotOpenSSLWarning: urllib3 v2 only supports OpenSSL 1.1.1+...`

Это предупреждение, не ошибка. Можно игнорировать. При желании:

```bash
pip install 'urllib3<2'
```

### ⚠️ `LangChainPendingDeprecationWarning: The default value of 'allowed_objects' will change...`

Тоже предупреждение из `langgraph`. Можно отключить:

```python
import warnings
warnings.filterwarnings("ignore", category=DeprecationWarning,
                        module="langgraph")
```

### Модель не вызывает инструменты

- Проверьте `ollama show <model> | grep capabilities` — должно быть `tools`;
- Уменьшите размер входного запроса или увеличьте `ollama.num_ctx` в конфиге;
- Уточните формулировку: «разбери файл …», «найди в каталоге …».

### `openssl: command not found`

```bash
sudo apt install openssl        # Debian/Ubuntu
brew install openssl            # macOS
```

### `openpyxl не установлен`

```bash
pip install openpyxl
```

### `PyYAML не установлен`

```bash
pip install pyyaml
```

Скрипт выведет `⚠ PyYAML не установлен, config.local.yaml проигнорирован`
и продолжит работу с встроенными значениями.

### Долгий ответ

- Уменьшите `ollama.num_ctx` (например, до 4096);
- Используйте GPU (`OLLAMA_NUM_GPU=1`);
- Задавайте более узкие вопросы (одна операция на запрос).

---

## Расширение

### Добавить свой инструмент

```python
from langchain_core.tools import tool

@tool
def my_tool(path: str) -> dict:
    """Одно предложение — что делает. Это описание видит LLM."""
    return {"ok": True}

TOOLS.append(my_tool)
```

Инструмент автоматически станет доступен агенту.

### Сменить модель

Через конфиг:

```yaml
ollama:
  model: qwen2.5:14b
```

Через CLI:

```bash
python cert_registry_agent.py --model qwen2.5:14b "…"
```

Через env:

```bash
export REGISTRY_MODEL=qwen2.5:14b
```

### Изменить системный промпт

Отредактируйте константу `SYSTEM_PROMPT_TEMPLATE` в `cert_registry_agent.py`.
Пути из конфига подставляются в промпт автоматически.

---

## Структура проекта

```
cert-registry-agent/
├── cert_registry_agent.py      # основной скрипт
├── config.example.yaml         # ШАБЛОН конфига (коммитится)
├── config.local.yaml           # локальный конфиг (НЕ коммитится, в .gitignore)
├── requirements.txt          # (опционально)
├── README.md
├── .gitignore
├── .gitattributes              # (опционально)
├── .pre-commit-config.yaml     # (опционально)
└── examples/                   # (опционально)
    ├── parse_cert.md
    ├── bulk_scan.md
    └── update_registry.md
```

---

## Проверочный чек-лист перед первым запуском

Пройдитесь по списку — это избавит от 90 % ошибок:

```bash
# 1. Python ≥ 3.10 в активном venv
python --version                # 3.10+

# 2. openssl в PATH
openssl version                 # OpenSSL 3.x

# 3. Ollama отвечает
curl -s http://localhost:11434/api/tags | head

# 4. Модель загружена и умеет tools
ollama list | grep t-lite
ollama show t-tech/T-lite-it-2.1:q8_0 | grep capabilities

# 5. config.local.yaml создан из шаблона
ls -la config.local.yaml
python cert_registry_agent.py --print-config

# 6. Реестр на месте (путь из конфига)
python -c "
import yaml
cfg = yaml.safe_load(open('config.local.yaml'))
print(cfg['registry']['path'])
"

# 7. Пакеты установлены
python -c "import langchain_ollama, langgraph, openpyxl, yaml; print('OK')"

# 8. Режим dry-run работает (без записи)
python cert_registry_agent.py --dry-run \
  "Прочитай реестр и покажи первые 3 строки"
```

Если все восемь пунктов зелёные — агент заработает с первого раза.

---

## Лицензия

MIT — используйте свободно, включая коммерческие проекты.

---

## Благодарности

- [Ollama](https://ollama.com/) — локальный рантайм LLM.
- [LangChain](https://python.langchain.com/) и [LangGraph](https://langchain-ai.github.io/langgraph/) — оркестрация агента.
- [openpyxl](https://openpyxl.readthedocs.io/) — работа с Excel.
- [PyYAML](https://pyyaml.org/) — чтение конфигурации.
- [OpenSSL](https://www.openssl.org/) — криптографический бэкенд.
