```markdown
# cert-registry-agent

Локальный ИИ-ассистент для ведения реестра SSL/TLS сертификатов, CSR и закрытых ключей.

Работает полностью офлайн: LLM запускается в [Ollama](https://ollama.com/), анализ криптофайлов — через системный `openssl`, реестр — Excel (`openpyxl`).

---

## Возможности

- 🔍 **Анализ сертификатов** X.509 в форматах PEM, DER, `.crt`, `.cer`, `.pem` — извлекает subject, issuer, срок действия, serial, SAN, Basic Constraints, SHA-256 отпечаток.
- 📝 **Анализ CSR** (`.csr`, `.req`) — subject, SAN, проверка подписи.
- 🔑 **Безопасная проверка ключей** — алгоритм (RSA/EC/Ed25519), статус, SHA-256 публичной части. **Содержимое закрытых ключей модели недоступно.**
- 📂 **Поиск файлов** по каталогам и расширениям.
- 📊 **Чтение реестра Excel** — автоопределение строки заголовков, постраничная выборка.
- ✏️ **Изменение реестра** — точечное обновление ячеек и добавление строк.
- 🧠 **Естественный язык** — все операции вызываются фразами на русском: «разбери сертификат…», «найди в папке…», «обнови ячейку…».
- 🛡 **Режим `--dry-run`** — прогон без записи на диск.

---

## Архитектура

```
       ┌────────────────┐
       │  Пользователь  │
       └───────┬────────┘
               │  запрос на русском
               ▼
       ┌────────────────────────┐
       │  LangGraph ReAct Agent │
       └───────────┬────────────┘
                   │  tool calling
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

> ⚠️ **Имя модели.** В реестре Ollama модель называется **`t-tech/T-lite-it-2.1:q4_K_M`**, а не `t-lite-it-2.1`. Именно поэтому скрипт по умолчанию получает ошибку `model 't-lite-it-2.1' not found`. Используйте полное имя при загрузке и при запуске скрипта.

> **Какие модели подходят.** Нужна поддержка **tool calling**. Хорошо работают:
> `t-tech/T-lite-it-2.1:q4_K_M`, `qwen2.5:7b`, `qwen2.5:14b`, `llama3.1:8b`, `mistral-nemo`,
> `DiTy/gemma-2-9b-it-russian-function-calling`.
>
> Модели без tool calling (например, ванильные `gemma2`, `phi3`) не подойдут — агент не сможет вызывать инструменты.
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

Убедитесь, что у вас Python **не ниже 3.10**:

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
# Явно указываем Python 3.12, чтобы не подхватился старый 3.9
python3.12 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate

# Проверим, что активировалась нужная версия
python --version
# Python 3.12.x
```

### 5. Установить Python-зависимости

```bash
pip install --upgrade pip
pip install langchain-ollama langchain-core langgraph openpyxl
```

Или через `requirements.txt`:

```bash
pip install -r requirements.txt
```

`requirements.txt`:
```
langchain-ollama>=0.2.0
langchain-core>=0.3.0
langgraph>=0.2.0
openpyxl>=3.1.0
```

### 6. Проверить, что `openssl` доступен

```bash
openssl version
# OpenSSL 3.x.x ...
```

Если команды нет — установите:

```bash
# Debian/Ubuntu
sudo apt install openssl
# macOS
brew install openssl
```

---

## Быстрый старт

Разовый запрос — разобрать сертификат и вывести ключевые поля:

```bash
python cert_registry_agent.py \
  --model t-tech/T-lite-it-2.1:q4_K_M \
  --registry IPS_requests_and_certificates.xlsx \
  --sheet Реестр \
  "Разбери сертификат IPS/SSL/tbank/openapi-mps.cer и покажи CN, издателя и дату окончания"
```

Чтобы не повторять имя модели каждый раз — задайте переменную окружения:

```bash
export REGISTRY_MODEL="t-tech/T-lite-it-2.1:q4_K_M"
python cert_registry_agent.py --registry IPS_requests_and_certificates.xlsx --sheet Реестр \
  "Разбери сертификат IPS/SSL/tbank/openapi-mps.cer и покажи CN, издателя и дату окончания"
```

Интерактивный режим:

```bash
python cert_registry_agent.py
>>> Найди в ./IPS/SSL все сертификаты с окончанием до 2027-01-01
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
| `--model` | `t-tech/T-lite-it-2.1:q4_K_M` | Имя модели в Ollama. Также читается из `REGISTRY_MODEL`. |
| `--base-url` | `http://localhost:11434` | Адрес Ollama. Также `OLLAMA_HOST`. |
| `--registry` | `IPS_requests_and_certificates.xlsx` | Путь к Excel-реестру. Подсказка для модели. |
| `--sheet` | `Реестр` | Имя листа по умолчанию. |
| `--dry-run` | выкл. | Не сохранять изменения в реестр. |
| `--stream` | выкл. | Печатать шаги агента (промежуточные сообщения). |
| `query` | — | Запрос одной строкой. Если не задан — интерактивный режим. |

### Сценарии

#### Анализ сертификата

```bash
python cert_registry_agent.py \
  "Разбери IPS/SSL/VISA/KZ_20241018/Visa Secure 3DS Server Client_10089467 20241018EMVCE05.pem"
```

Агент вызовет `parse_certificate` и вернёт subject, issuer, даты, serial, SAN, Basic Constraints.

#### Массовая проверка папки

```bash
python cert_registry_agent.py \
  "Найди в ./csr_req/АО_ТКП_20260707 все .cer-файлы, разбери каждый и составь таблицу: CN, дата окончания, дней осталось"
```

#### Сверка CSR ↔ ключ ↔ сертификат

```bash
python cert_registry_agent.py \
  "Сравни SHA-256 публичной части у файлов \
   csr_req/АО_ТКП_20260707/app.tch.ru/app.tch.ru.csr, \
   csr_req/АО_ТКП_20260707/app.tch.ru/app.tch.ru.key и \
   csr_req/АО_ТКП_20260707/app.tch.ru/app.tch.ru.cer \
   — совпадают ли они? Доложи результат."
```

#### Обновление реестра (сначала dry-run)

```bash
python cert_registry_agent.py --dry-run \
  --registry IPS_requests_and_certificates.xlsx --sheet Реестр \
  "В строке 30 замени колонку H на '31–90 дней', а колонку N на 'Обновлён: сегодня'"
```

Проверьте вывод. Если всё верно — уберите `--dry-run`:

```bash
python cert_registry_agent.py \
  --registry IPS_requests_and_certificates.xlsx --sheet Реестр \
  "В строке 30 замени колонку H на '31–90 дней'"
```

#### Добавление новой записи

```bash
python cert_registry_agent.py --dry-run \
  "Добавь в лист Реестр новую строку со значениями: \
   164, 'VISA', 'PROD', 'Server', 'Сертификат + запрос', 'Полный комплект', \
   'new.example.com', 'IPS LLC'"
```

---

## Инструменты, доступные модели

| Инструмент | Что делает | Безопасность |
|---|---|---|
| `parse_certificate(path)` | Разбирает X.509 сертификат (PEM/DER) | Только чтение |
| `parse_csr(path)` | Разбирает CSR (PKCS#10) | Только чтение |
| `parse_private_key(path)` | Возвращает алгоритм, статус, SHA-256 публичной части | **Содержимое ключа не выводится** |
| `find_files(dir, extensions)` | Рекурсивный поиск файлов | Только чтение |
| `find_registry_files(dir)` | Ищет `.xlsx` в каталоге | Только чтение |
| `read_registry(path, sheet, max_rows)` | Читает лист Excel, сам находит строку заголовков | Только чтение |
| `update_registry_cell(path, sheet, row, column, value)` | Меняет одну ячейку | Пишет; уважает `--dry-run` |
| `add_registry_row(path, sheet, values)` | Добавляет строку в конец листа | Пишет; уважает `--dry-run` |

---

## Безопасность

1. **Закрытые ключи не попадают в LLM.** `parse_private_key` вызывает только
   `openssl pkey -check` и `openssl pkey -pubout`, извлекая исключительно
   метаданные и SHA-256 публичной части. Приватный материал остаётся в
   процессе `openssl`.

2. **Запись в реестр контролируется `--dry-run`.** Перед первым изменением
   боевого файла обязательно прогоните команду с `--dry-run`.

3. **Резервные копии.** `openpyxl` сохраняет файл «на месте». Перед первым
   реальным запуском сделайте копию:

   ```bash
   cp IPS_requests_and_certificates.xlsx IPS_requests_and_certificates.xlsx.bak
   ```

4. **Права доступа.** Запускайте агента под пользователем с минимально
   необходимыми правами на файлы реестра и каталоги с сертификатами.

5. **Сетевой доступ.** Ollama по умолчанию слушает `127.0.0.1:11434`.
   Не выставляйте его в публичную сеть без аутентификации.

---

## Устранение неполадок

### ❌ `zsh: command not found: python`

В macOS/Linux команда `python` часто отсутствует — есть только `python3`.
Есть три варианта.

**Вариант 1 — использовать `python3` (быстро):**

```bash
python3 cert_registry_agent.py --model t-tech/T-lite-it-2.1:q4_K_M ...
```

**Вариант 2 — venv (рекомендуется).** В активированном окружении
появляется команда `python`:

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python --version         # Python 3.12.x
```

**Вариант 3 — алиас в `~/.zshrc`:**

```bash
echo 'alias python=python3' >> ~/.zshrc
echo 'alias pip=pip3'       >> ~/.zshrc
source ~/.zshrc
```

> ⚠️ Это создаст `python` = `python3` **глобально**. Безопаснее
> вариант 2. Чтобы убрать — удалите строки из `~/.zshrc`.

### ❌ `ollama._types.ResponseError: model 't-lite-it-2.1' not found (status code: 404)`

Причина — в реестре Ollama модель называется **`t-tech/T-lite-it-2.1:q4_K_M`**
(или `:q8_0`, `:fp16` — зависит от квантования). Короткое имя `t-lite-it-2.1`
не найдётся.

**Что делать:**

1. Загрузите модель с полным именем:

   ```bash
   ollama pull t-tech/T-lite-it-2.1:q4_K_M
   ```

2. Убедитесь, что она есть:

   ```bash
   ollama list
   ollama show t-tech/T-lite-it-2.1:q4_K_M | grep capabilities
   # capabilities: tools
   ```

3. Передайте полное имя в скрипт:

   ```bash
   python cert_registry_agent.py \
     --model t-tech/T-lite-it-2.1:q4_K_M \
     --registry IPS_requests_and_certificates.xlsx --sheet Реестр \
     "Разбери сертификат IPS/SSL/tbank/openapi-mps.cer"
   ```

   Или через переменную окружения:

   ```bash
   export REGISTRY_MODEL="t-tech/T-lite-it-2.1:q4_K_M"
   ```

   Либо поменяйте значение по умолчанию в `cert_registry_agent.py`:

   ```python
   parser.add_argument("--model",
       default=os.environ.get("REGISTRY_MODEL", "t-tech/T-lite-it-2.1:q4_K_M"),
       help="Имя модели в Ollama")
   ```

### ❌ `TypeError: 'type' object is not subscriptable` / ошибки аннотаций

Причина — используется **Python 3.9**. Скрипт написан под Python 3.10+,
где появился синтаксис `list[str]`, `dict | None`.

Проверьте версию:

```bash
python --version
```

Если это 3.9 — есть два пути:

**Путь А (рекомендуемый):** пересоздайте venv с Python 3.10+:

```bash
brew install python@3.12              # macOS
python3.12 -m venv .venv-new
source .venv-new/bin/activate
pip install --upgrade pip
pip install langchain-ollama langchain-core langgraph openpyxl
python --version                      # 3.12.x
```

**Путь Б (быстрый):** адаптируйте скрипт под 3.9. Замените в
`cert_registry_agent.py` все аннотации вида `list[str]` и `dict | None`
на совместимые:

```python
from typing import Optional, List, Dict, Any, Tuple

# list[str]          →  List[str]
# dict | None        →  Optional[Dict[str, Any]]
# tuple[int, str, str] →  Tuple[int, str, str]
```

### ❌ `Connection refused` при обращении к Ollama

```bash
# Проверить, что сервер запущен
curl http://localhost:11434/api/tags

# Если нет — запустить
ollama serve
```

Если Ollama на другой машине — задайте `OLLAMA_HOST`:

```bash
export OLLAMA_HOST=http://192.168.1.10:11434
```

### ⚠️ `NotOpenSSLWarning: urllib3 v2 only supports OpenSSL 1.1.1+, currently the 'ssl' module is compiled with 'LibreSSL 2.8.3'`

Это **предупреждение, а не ошибка**. Работе не мешает — можно игнорировать.
Если раздражает, понизьте `urllib3`:

```bash
pip install 'urllib3<2'
```

> Учтите, что это может задеть другие пакеты. Применяйте только внутри
> изолированного venv.

### ⚠️ `LangChainPendingDeprecationWarning: The default value of 'allowed_objects' will change...`

Тоже **предупреждение**. Приходит из `langgraph` и не мешает работе.
Отключить конкретно его можно так:

```python
import warnings
warnings.filterwarnings("ignore", category=DeprecationWarning,
                        module="langgraph")
```

### Модель не вызывает инструменты

Признак: агент отвечает текстом, но не выполняет разбор файла.

Причины:

- выбранная модель не поддерживает tool calling — проверьте
  `ollama show <model> | grep capabilities`. Переключитесь на
  `t-tech/T-lite-it-2.1:q4_K_M`, `qwen2.5:7b` или `llama3.1:8b`;
- контекст переполнен — уменьшите размер входного запроса или
  увеличьте `num_ctx` в `build_agent()`;
- модель не поняла формулировку — уточните путь и действие
  («разбери файл …», «найди в папке …»).

### `openssl: command not found`

```bash
sudo apt install openssl        # Debian/Ubuntu
brew install openssl            # macOS
# Windows: используйте WSL или Git Bash с openssl
```

### `openpyxl не установлен`

```bash
pip install openpyxl
```

### Ошибка чтения кириллических имён листов

Убедитесь, что файл сохранён в кодировке UTF-8 и что `--sheet` совпадает
с именем точно (включая пробелы). Посмотреть имена листов:

```bash
python -c "from openpyxl import load_workbook; \
print(load_workbook('IPS_requests_and_certificates.xlsx', read_only=True).sheetnames)"
```

### Агент не находит заголовки в Excel

`read_registry` ищет первую строку среди первых 10 строк, где есть ≥3
непустые ячейки. Если у вас шапка больше — увеличьте диапазон поиска
в функции `read_registry`.

### Долгий ответ

Модели 7–8B обычно укладываются в несколько секунд на CPU. Если медленно:

- уменьшите `num_ctx` (например, до 4096);
- используйте GPU (`OLLAMA_NUM_GPU=1`);
- задавайте более узкие вопросы (одна операция на запрос).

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

```bash
python cert_registry_agent.py --model qwen2.5:14b "…"
# или
export REGISTRY_MODEL=qwen2.5:14b
```

### Изменить системный промпт

Отредактируйте константу `SYSTEM_PROMPT` в `cert_registry_agent.py`.
Правила и формат ответа задаются именно там.

---

## Структура проекта

```
cert-registry-agent/
├── cert_registry_agent.py      # основной скрипт
├── requirements.txt
├── README.md
└── examples/                   # (опционально) примеры запросов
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
ollama show t-tech/T-lite-it-2.1:q4_K_M | grep capabilities

# 5. Реестр на месте
ls -la IPS_requests_and_certificates.xlsx

# 6. Пакеты установлены
python -c "import langchain_ollama, langgraph, openpyxl; print('OK')"

# 7. Сертификат для теста существует
ls -la IPS/SSL/tbank/openapi-mps.cer
```

Если все семь пунктов зелёные — агент заработает с первого раза.

---

## Лицензия

MIT — используйте свободно, включая коммерческие проекты.

---

## Благодарности

- [Ollama](https://ollama.com/) — локальный рантайм LLM.
- [LangChain](https://python.langchain.com/) и [LangGraph](https://langchain-ai.github.io/langgraph/) — оркестрация агента.
- [openpyxl](https://openpyxl.readthedocs.io/) — работа с Excel.
- [OpenSSL](https://www.openssl.org/) — криптографический бэкенд.
```
