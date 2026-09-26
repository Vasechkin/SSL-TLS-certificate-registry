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
| Python | ≥ 3.10 | Используется `list[str]`, `dict \| None` |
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

# Скачать рекомендуемую модель
ollama pull t-lite-it-2.1

# Проверить, что модель отвечает и поддерживает tools
ollama run t-lite-it-2.1 "Привет! Ответь одним словом: работает?"
```

> **Какие модели подходят.** Нужна поддержка **tool calling**. Хорошо работают:
> `t-lite-it-2.1`, `qwen2.5:7b`, `qwen2.5:14b`, `llama3.1:8b`, `mistral-nemo`,
> `DiTy/gemma-2-9b-it-russian-function-calling` (загружается через `ollama create` из GGUF).
>
> Модели без tool calling (например, ванильные `gemma2`, `phi3`) не подойдут — агент не сможет вызывать инструменты.

### 2. Клонировать репозиторий и создать окружение

```bash
git clone <repo-url> cert-registry-agent
cd cert-registry-agent

python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
```

### 3. Установить Python-зависимости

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

### 4. Проверить, что `openssl` доступен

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
  --registry IPS_requests_and_certificates.xlsx \
  --sheet Реестр \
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
| `--model` | `t-lite-it-2.1` | Имя модели в Ollama. Также читается из `REGISTRY_MODEL`. |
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

### «Connection refused» при обращении к Ollama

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

### Модель не вызывает инструменты

Признак: агент отвечает текстом, но не выполняет разбор файла.
Причины:

- выбранная модель не поддерживает tool calling — переключитесь на
  `qwen2.5:7b`, `llama3.1:8b` или `t-lite-it-2.1`;
- контекст переполнен — уменьшите размер входного запроса или
  увеличьте `num_ctx` в `build_agent()`;
- модель не поняла формулировку — уточните путь и действие
  («разбери файл …», «найди в папке …»).

Проверить поддержку tool calling у модели:

```bash
ollama show t-lite-it-2.1
# В выводе должно быть: capabilities: tools
```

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

## Лицензия

MIT — используйте свободно, включая коммерческие проекты.

---

## Благодарности

- [Ollama](https://ollama.com/) — локальный рантайм LLM.
- [LangChain](https://python.langchain.com/) и [LangGraph](https://langchain-ai.github.io/langgraph/) — оркестрация агента.
- [openpyxl](https://openpyxl.readthedocs.io/) — работа с Excel.
- [OpenSSL](https://www.openssl.org/) — криптографический бэкенд.
```
