"""
Ассистент по управлению реестром сертификатов, ключей и CSR.

Возможности:
  - анализ X.509 сертификатов (PEM/DER/CRT/CER) через openssl;
  - анализ CSR (.csr, .req) через openssl;
  - безопасный анализ закрытых ключей (только метаданные);
  - поиск файлов в настроенных каталогах;
  - чтение/запись реестра в Excel (.xlsx) через openpyxl;
  - всё через локальную LLM в Ollama с поддержкой tool calling.

Конфигурация:
  Все приватные пути (к реестру, к каталогам с сертификатами) и параметры
  Ollama вынесены в config.local.yaml. Он перечислен в .gitignore и в
  репозиторий не попадает. Шаблон — config.example.yaml.

Безопасность: содержимое закрытых ключей НИКОГДА не выводится в модель.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
import time
import warnings
from pathlib import Path
from typing import Any, Optional

try:
    import yaml
except ImportError:
    yaml = None

from langchain_core.tools import tool
from langchain_ollama import ChatOllama

try:
    from openpyxl import load_workbook
    from openpyxl.utils import column_index_from_string
except ImportError:
    load_workbook = None


# ─────────────────────────────────────────────────────────────────────────────
# Конфигурация
# ─────────────────────────────────────────────────────────────────────────────

OPENSSL = shutil.which("openssl") or "openssl"
DRY_RUN = False

DEFAULT_CONFIG_PATHS = [
    Path("config.local.yaml"),
    Path("config.local.yml"),
    Path.home() / ".config" / "cert-registry-agent" / "config.yaml",
    Path.home() / ".cert-registry-agent.yaml",
]

DEFAULT_CONFIG: dict[str, Any] = {
    "registry": {
        "path": "IPS_requests_and_certificates.xlsx",
        "sheet": "Реестр",
    },
    "certificates": {
        "roots": [],
    },
    "ollama": {
        "model": "t-tech/T-lite-it-2.1:q8_0",
        "base_url": "http://localhost:11434",
        "temperature": 0.0,
        "num_ctx": 8192,
    },
    "agent": {
        "dry_run": False,
        "max_rows_in_registry_read": 30,
    },
    "inbox": {
        "path": "in",
        "processed": "in/processed",
        "failed": "in/failed",
        "max_file_bytes": 20 * 1024 * 1024,
        "destinations": {},
    },
}

CONFIG: dict[str, Any] = {}


def _deep_merge(base: dict, overlay: dict) -> dict:
    result = dict(base)
    for k, v in overlay.items():
        if k in result and isinstance(result[k], dict) and isinstance(v, dict):
            result[k] = _deep_merge(result[k], v)
        else:
            result[k] = v
    return result


def _resolve_config_path(explicit: Optional[str] = None) -> Optional[Path]:
    if explicit:
        p = Path(explicit).expanduser()
        return p if p.exists() else None

    env_path = os.environ.get("REGISTRY_CONFIG")
    if env_path:
        p = Path(env_path).expanduser()
        return p if p.exists() else None

    for p in DEFAULT_CONFIG_PATHS:
        if p.exists():
            return p
    return None


def load_config(explicit: Optional[str] = None) -> dict:
    cfg = {
        "registry": dict(DEFAULT_CONFIG["registry"]),
        "certificates": dict(DEFAULT_CONFIG["certificates"]),
        "ollama": dict(DEFAULT_CONFIG["ollama"]),
        "agent": dict(DEFAULT_CONFIG["agent"]),
        "inbox": dict(DEFAULT_CONFIG["inbox"]),
    }

    path = _resolve_config_path(explicit)
    if path is None:
        if explicit:
            print(f"⚠  Указанный --config {explicit} не найден, "
                  f"используются значения по умолчанию.", file=sys.stderr)
        return cfg

    if yaml is None:
        print("⚠  PyYAML не установлен, config.local.yaml проигнорирован. "
              "Установите: pip install pyyaml", file=sys.stderr)
        return cfg

    try:
        with open(path, encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
    except yaml.YAMLError as e:
        print(f"⚠  Ошибка чтения {path}: {e}", file=sys.stderr)
        return cfg
    except OSError as e:
        print(f"⚠  Не удалось открыть {path}: {e}", file=sys.stderr)
        return cfg

    if not isinstance(data, dict):
        print(f"⚠  {path} должен содержать YAML-словарь на верхнем уровне.",
              file=sys.stderr)
        return cfg

    cfg = _deep_merge(cfg, data)

    if not data.get("ollama", {}).get("model") and os.environ.get("REGISTRY_MODEL"):
        cfg["ollama"]["model"] = os.environ["REGISTRY_MODEL"]
    if not data.get("ollama", {}).get("base_url") and os.environ.get("OLLAMA_HOST"):
        cfg["ollama"]["base_url"] = os.environ["OLLAMA_HOST"]

    return cfg


def _get_roots() -> list[Path]:
    """Вернуть список корней certificates.roots как Path-объектов."""
    roots = CONFIG["certificates"].get("roots") or []
    if isinstance(roots, str):
        roots = [roots]
    return [Path(r).expanduser() for r in roots]


def _resolve_crypto_path(path: str) -> Optional[Path]:
    """
    Разрешить путь к криптофайлу.

    Порядок попыток:
      1. Как есть (абсолютный или относительно текущей рабочей директории).
      2. Присоединить к каждому certificates.root из конфига.
      3. Отбросить первый компонент пути, если он совпадает с именем
         (basename) одного из roots, и присоединить оставшуюся часть.
      4. Присоединить к родителю каждого root — на случай, если в реестре
         путь записан как "IPS/SSL/...", а root настроен как ".../IPS".

    Возвращает Path, если файл существует, иначе None.
    """
    if not path:
        return None

    p = Path(path).expanduser()

    # 1. Как есть
    if p.exists():
        return p
    if p.is_absolute():
        return None

    roots = _get_roots()
    if not roots:
        return None

    # 2. Простой join с каждым root
    for rp in roots:
        candidate = rp / p
        if candidate.exists():
            return candidate

    # 3. Отбросить первый компонент, если он совпадает с basename root
    parts = p.parts
    if len(parts) >= 2:
        first = parts[0]
        rest = Path(*parts[1:])
        for rp in roots:
            if rp.name == first:
                candidate = rp / rest
                if candidate.exists():
                    return candidate

    # 4. Join с родителем root (частый случай: root = ".../IPS",
    #    а в реестре путь записан как "IPS/SSL/...")
    for rp in roots:
        candidate = rp.parent / p
        if candidate.exists():
            return candidate

    return None


def _not_found_error(path: str) -> dict:
    """Стандартизованный ответ, когда файл не найден."""
    roots = [str(r) for r in _get_roots()]
    return {
        "error": f"file not found: {path}",
        "hint": ("Путь может быть относительным — попробуйте передать полный путь "
                 "или проверьте certificates.roots в config.local.yaml."),
        "searched_in_roots": roots or ["(certificates.roots пуст в конфиге)"],
        "cwd": str(Path.cwd()),
    }


# ─────────────────────────────────────────────────────────────────────────────
# Системный промпт (строится динамически из config)
# ─────────────────────────────────────────────────────────────────────────────

SYSTEM_PROMPT_TEMPLATE = """Ты — ассистент по управлению реестром сертификатов, ключей и CSR.
Работаешь с локальными файлами (PEM, CRT, CER, CSR, KEY) и таблицей реестра (Excel).

Текущая конфигурация:
- Реестр: {registry_path}
- Лист по умолчанию: {registry_sheet}
- Каталоги с сертификатами:
{roots_list}

Правила:
1. Для анализа сертификата ВСЕГДА вызывай parse_certificate.
2. Для анализа CSR — parse_csr.
3. Для анализа ключа — parse_private_key (он вернёт только метаданные,
   содержимое закрытого ключа тебе недоступно — так и должно быть).
4. Пути. Если пользователь передал относительный путь (например,
   "IPS/SSL/VISA/foo.pem"), передавай его в parse_* БЕЗ изменений —
   инструмент сам попробует разрешить его через certificates.roots.
   Не склеивай пути вручную.
5. Если parse_* вернул ошибку "file not found" и подсказал searched_in_roots:
   - сначала перепроверь путь через find_files (можно без аргументов —
     тогда поиск идёт по всем roots из конфига);
   - если find_files не нашёл файл, честно сообщи пользователю и попроси
     уточнить полный путь. НЕ выдумывай пути и НЕ считай, что файл есть.
6. Изменения в реестр вноси ТОЛЬКО через update_registry_cell или
   add_registry_row. Перед записью сначала прочитай реестр (read_registry) —
   узнай номера строк и колонок. Если путь к реестру не указан —
   используй путь из конфигурации.
7. Отвечай на русском, кратко, по делу. Приводи конкретные значения
   (subject, issuer, not_before, not_after, serial, SHA-256 отпечаток).
8. Если чего-то не хватает (пути, имени листа, номера строки) — сначала
   уточни у пользователя, потом действуй.
"""


def build_system_prompt() -> str:
    roots = CONFIG["certificates"]["roots"] or ["(не заданы)"]
    if isinstance(roots, str):
        roots = [roots]
    roots_list = "\n".join(f"  - {r}" for r in roots)
    return SYSTEM_PROMPT_TEMPLATE.format(
        registry_path=CONFIG["registry"]["path"],
        registry_sheet=CONFIG["registry"]["sheet"],
        roots_list=roots_list,
    )


# ─────────────────────────────────────────────────────────────────────────────
# Низкоуровневые обёртки над openssl
# ─────────────────────────────────────────────────────────────────────────────

def _run_text(cmd: list[str], timeout: int = 30) -> tuple[int, str, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired:
        return -1, "", "timeout"
    except FileNotFoundError as e:
        return -1, "", str(e)


def _run_bytes(cmd: list[str], timeout: int = 30,
               input_data: Optional[bytes] = None) -> tuple[int, bytes, bytes]:
    try:
        p = subprocess.run(cmd, input=input_data, capture_output=True, timeout=timeout)
        return p.returncode, p.stdout, p.stderr
    except Exception as e:
        return -1, b"", str(e).encode()


def _x509_raw(path: str, inform: str, extra: list[str]) -> Optional[str]:
    code, out, _ = _run_text([OPENSSL, "x509", "-in", path, "-inform", inform,
                              "-noout", *extra])
    return out if code == 0 else None


def _parse_x509(path: str) -> dict:
    resolved = _resolve_crypto_path(path)
    if resolved is None:
        return _not_found_error(path)
    p = resolved

    for inform in ("PEM", "DER"):
        base = _x509_raw(str(p), inform,
                         ["-subject", "-issuer", "-dates", "-serial",
                          "-fingerprint", "-sha256"])
        if base is None:
            continue

        result: dict[str, Any] = {"path": str(p), "input_path": path, "format": inform}
        for line in base.splitlines():
            line = line.strip()
            if line.startswith("subject="):
                result["subject"] = line.split("=", 1)[1].strip()
            elif line.startswith("issuer="):
                result["issuer"] = line.split("=", 1)[1].strip()
            elif line.startswith("notBefore="):
                result["not_before"] = line.split("=", 1)[1].strip()
            elif line.startswith("notAfter="):
                result["not_after"] = line.split("=", 1)[1].strip()
            elif line.startswith("serial="):
                result["serial"] = line.split("=", 1)[1].strip()
            elif "Fingerprint=" in line:
                result["sha256_fingerprint"] = line.split("=", 1)[1].strip()

        san = _x509_raw(str(p), inform, ["-ext", "subjectAltName"])
        if san:
            result["san"] = san.strip()

        bc = _x509_raw(str(p), inform, ["-ext", "basicConstraints"])
        if bc:
            result["basic_constraints"] = bc.strip()
            result["is_ca"] = "CA:TRUE" in bc.upper()

        return result

    return {"path": str(p), "input_path": path,
            "error": "openssl x509 не смог разобрать файл (не PEM/DER?)"}


def _parse_csr(path: str) -> dict:
    resolved = _resolve_crypto_path(path)
    if resolved is None:
        return _not_found_error(path)
    p = resolved

    code, out, err = _run_text(
        [OPENSSL, "req", "-in", str(p), "-noout", "-subject", "-verify"]
    )
    if code != 0:
        return {"path": str(p), "input_path": path,
                "error": err.strip()[:300] or "openssl req failed"}

    result: dict[str, Any] = {"path": str(p), "input_path": path}
    for line in out.splitlines():
        line = line.strip()
        if line.startswith("subject="):
            result["subject"] = line.split("=", 1)[1].strip()
        elif "verify OK" in line:
            result["signature"] = "OK"

    code, out, _ = _run_text([OPENSSL, "req", "-in", str(p), "-noout", "-text"])
    if code == 0:
        for line in out.splitlines():
            if "Subject Alternative Name" in line:
                result["san"] = line.split(":", 1)[1].strip()
                break

    return result


def _parse_key(path: str) -> dict:
    resolved = _resolve_crypto_path(path)
    if resolved is None:
        return _not_found_error(path)
    p = resolved

    result: dict[str, Any] = {"path": str(p), "input_path": path}

    code, out, err = _run_text([OPENSSL, "pkey", "-in", str(p), "-noout", "-check"])
    if code != 0:
        result["status"] = "encrypted or invalid"
        result["hint"] = (err.strip().splitlines()[-1] if err.strip() else "")[:200]
        return result

    result["status"] = "ok"
    if "RSA" in out:
        result["algorithm"] = "RSA"
    elif "EC" in out:
        result["algorithm"] = "EC"
    elif "ED25519" in out.upper():
        result["algorithm"] = "Ed25519"

    code, pub_der, _ = _run_bytes(
        [OPENSSL, "pkey", "-in", str(p), "-pubout", "-outform", "DER"]
    )
    if code == 0 and pub_der:
        result["public_key_sha256"] = hashlib.sha256(pub_der).hexdigest()

    return result


# ─────────────────────────────────────────────────────────────────────────────
# Инструменты (tools) для LLM
# ─────────────────────────────────────────────────────────────────────────────

@tool
def parse_certificate(path: str) -> dict:
    """Разобрать X.509 сертификат (PEM/DER/CRT/CER).

    Путь может быть относительным — инструмент сам разрешает его через
    certificates.roots из конфига. Возвращает subject, issuer, not_before,
    not_after, serial, sha256_fingerprint, SAN, basicConstraints, is_ca.
    Если файл не найден — вернёт error + searched_in_roots."""
    return _parse_x509(path)


@tool
def parse_csr(path: str) -> dict:
    """Разобрать CSR/PKCS#10 (.csr, .req). Путь разрешается через roots.
    Возвращает subject, SAN, статус подписи."""
    return _parse_csr(path)


@tool
def parse_private_key(path: str) -> dict:
    """Проверить закрытый ключ (RSA/EC/Ed25519). Возвращает только метаданные:
    алгоритм, статус, SHA-256 публичной части. Содержимое ключа не раскрывается.
    Путь разрешается через roots."""
    return _parse_key(path)


@tool
def resolve_path(path: str) -> dict:
    """Разрешить относительный путь через certificates.roots из конфига.
    Возвращает {"resolved": "/abs/path", "exists": true/false} или {"error": ...}.
    Полезно, если нужно проверить существование файла до его разбора."""
    resolved = _resolve_crypto_path(path)
    if resolved is None:
        return _not_found_error(path)
    return {"input_path": path, "resolved": str(resolved), "exists": True}


@tool
def list_certificate_roots() -> dict:
    """Показать текущую конфигурацию: путь к реестру, лист по умолчанию,
    корневые каталоги с сертификатами. Вызывай, если не знаешь, где искать."""
    return {
        "registry_path": CONFIG["registry"]["path"],
        "registry_sheet": CONFIG["registry"]["sheet"],
        "certificate_roots": [str(r) for r in _get_roots()],
    }


@tool
def find_files(directory: str = "", extensions: Optional[list[str]] = None) -> list[str]:
    """Найти файлы (рекурсивно) по расширениям.

    directory — если пусто, ищет во всех каталогах из certificates.roots.
    extensions — например ['.csr', '.pem', '.crt', '.cer', '.key'].
    По умолчанию ищет типичные крипто-расширения."""
    if directory:
        roots = [Path(directory).expanduser()]
    else:
        roots = _get_roots()

    if not roots:
        return ["error: directory не указан и certificates.roots пуст в config.local.yaml"]

    if not extensions:
        extensions = [".csr", ".req", ".pem", ".crt", ".cer", ".key", ".p7b", ".xlsx"]
    exts = {e.lower() for e in extensions}

    found: list[str] = []
    for root in roots:
        if not root.exists() or not root.is_dir():
            found.append(f"error: not a directory: {root}")
            continue
        for p in root.rglob("*"):
            if p.is_file() and p.suffix.lower() in exts:
                found.append(str(p))
    return sorted(found)


@tool
def find_registry_files(directory: str = "") -> list[str]:
    """Найти файлы реестра (*.xlsx) в каталоге рекурсивно.
    Если directory пусто — ищет во всех certificates.roots."""
    roots = [Path(directory).expanduser()] if directory else _get_roots()
    if not roots:
        return ["error: directory не указан и certificates.roots пуст в config.local.yaml"]

    found: list[str] = []
    for root in roots:
        if not root.exists():
            found.append(f"error: not found: {root}")
            continue
        found.extend(str(p) for p in root.rglob("*.xlsx"))
    return sorted(found)


def _require_openpyxl() -> Optional[str]:
    if load_workbook is None:
        return "openpyxl не установлен: pip install openpyxl"
    return None


def _resolve_registry_path(path: str) -> str:
    if path:
        return path
    return CONFIG["registry"]["path"]


def _resolve_registry_sheet(sheet: Optional[str]) -> str:
    if sheet:
        return sheet
    return CONFIG["registry"]["sheet"]


@tool
def read_registry(path: str = "", sheet: Optional[str] = None, max_rows: int = 0) -> dict:
    """Прочитать лист Excel-реестра.

    path — если пусто, берётся из конфига (registry.path).
    sheet — если не указан, берётся из конфига (registry.sheet).
    max_rows — если 0, берётся из конфига (agent.max_rows_in_registry_read)."""
    err = _require_openpyxl()
    if err:
        return {"error": err}

    path = _resolve_registry_path(path)
    sheet = _resolve_registry_sheet(sheet)
    if not max_rows:
        max_rows = int(CONFIG["agent"]["max_rows_in_registry_read"])

    p = Path(path).expanduser()
    if not p.exists():
        return {"error": f"file not found: {p}",
                "hint": "Проверь registry.path в config.local.yaml"}

    wb = load_workbook(p, read_only=True, data_only=True)
    try:
        if sheet not in wb.sheetnames:
            return {"error": f"sheet not found: {sheet}",
                    "sheet_names": wb.sheetnames}

        ws = wb[sheet]
        all_rows = list(ws.iter_rows(values_only=True))

        header_row_idx = 0
        headers: list[str] = []
        for i, row in enumerate(all_rows[:10]):
            non_empty = [c for c in row if c not in (None, "")]
            if len(non_empty) >= 3:
                header_row_idx = i
                headers = [str(c) if c is not None else "" for c in row]
                break

        sample: list[dict] = []
        for i, row in enumerate(
            all_rows[header_row_idx + 1: header_row_idx + 1 + max_rows],
            start=header_row_idx + 2,
        ):
            cells = list(row) + [None] * (len(headers) - len(row))
            sample.append({
                "row": i,
                "values": [str(v) if v is not None else "" for v in cells[:len(headers)]],
            })

        return {
            "path": str(p),
            "sheet": sheet,
            "sheet_names": wb.sheetnames,
            "header_row": header_row_idx + 1,
            "headers": headers,
            "rows": sample,
        }
    finally:
        wb.close()


@tool
def update_registry_cell(path: str = "", sheet: str = "", row: int = 0,
                         column: str = "", value: str = "") -> dict:
    """Обновить одну ячейку в реестре.
    path/sheet по умолчанию берутся из конфига.
    column — буква столбца (A, B, ...), row — номер строки (1-based).
    В режиме --dry-run изменения не сохраняются."""
    err = _require_openpyxl()
    if err:
        return {"error": err}
    if not column or not row:
        return {"error": "нужны column и row"}

    path = _resolve_registry_path(path)
    sheet = _resolve_registry_sheet(sheet or None)

    if DRY_RUN:
        return {"dry_run": True, "would_set": f"{sheet}!{column.upper()}{row} = {value!r}"}

    p = Path(path).expanduser()
    if not p.exists():
        return {"error": f"file not found: {p}"}

    wb = load_workbook(p)
    try:
        if sheet not in wb.sheetnames:
            return {"error": f"sheet not found: {sheet}",
                    "sheet_names": wb.sheetnames}
        ws = wb[sheet]
        col_idx = column_index_from_string(column.upper())
        old = ws.cell(row=row, column=col_idx).value
        ws.cell(row=row, column=col_idx, value=value)
        wb.save(p)
        return {"ok": True, "cell": f"{sheet}!{column.upper()}{row}",
                "old": str(old), "new": value}
    finally:
        wb.close()


@tool
def add_registry_row(path: str = "", sheet: str = "",
                     values: Optional[list[str]] = None) -> dict:
    """Добавить новую строку в конец листа реестра.
    path/sheet по умолчанию берутся из конфига.
    values — список значений по порядку колонок (A, B, C, ...).
    В режиме --dry-run изменения не сохраняются."""
    err = _require_openpyxl()
    if err:
        return {"error": err}
    if not values:
        return {"error": "нужен непустой список values"}

    path = _resolve_registry_path(path)
    sheet = _resolve_registry_sheet(sheet or None)

    if DRY_RUN:
        return {"dry_run": True, "would_append_to": sheet, "values": values}

    p = Path(path).expanduser()
    if not p.exists():
        return {"error": f"file not found: {p}"}

    wb = load_workbook(p)
    try:
        if sheet not in wb.sheetnames:
            return {"error": f"sheet not found: {sheet}",
                    "sheet_names": wb.sheetnames}
        ws = wb[sheet]
        new_row = ws.max_row + 1
        for i, v in enumerate(values, start=1):
            ws.cell(row=new_row, column=i, value=v)
        wb.save(p)
        return {"ok": True, "row": new_row, "sheet": sheet,
                "cells_written": len(values)}
    finally:
        wb.close()


# ─────────────────────────────────────────────────────────────────────────────
# Сборка агента
# ─────────────────────────────────────────────────────────────────────────────

TOOLS = [
    parse_certificate,
    parse_csr,
    parse_private_key,
    resolve_path,
    list_certificate_roots,
    find_files,
    find_registry_files,
    read_registry,
    update_registry_cell,
    add_registry_row,
]


def _make_agent(llm, tools, prompt: str):
    """
    Создать ReAct-агента.

    Пробует новый API `langchain.agents.create_agent` (LangGraph V1+).
    Если он недоступен — откатывается на `langgraph.prebuilt.create_react_agent`
    с подавлением предупреждения о deprecated.
    """
    # 1. Пробуем новый API
    try:
        from langchain.agents import create_agent as _new_create_agent  # type: ignore
        try:
            return _new_create_agent(llm, tools, system_prompt=prompt)
        except TypeError:
            return _new_create_agent(llm, tools, prompt=prompt)
    except ImportError:
        pass

    # 2. Fallback на старый API с подавлением предупреждения
    with warnings.catch_warnings():
        warnings.filterwarnings(
            "ignore",
            message=r".*create_react_agent has been moved.*",
        )
        warnings.filterwarnings(
            "ignore",
            category=DeprecationWarning,
            module=r"langgraph\..*",
        )
        from langgraph.prebuilt import create_react_agent  # type: ignore
        return create_react_agent(llm, tools, prompt=prompt)


def build_agent(model: str, base_url: str,
                temperature: float = 0.0, num_ctx: int = 8192):
    llm = ChatOllama(
        model=model,
        base_url=base_url,
        temperature=temperature,
        num_ctx=num_ctx,
    )
    return _make_agent(llm, TOOLS, build_system_prompt())


# ─────────────────────────────────────────────────────────────────────────────
# CLI
# ─────────────────────────────────────────────────────────────────────────────

def _print_result(result: dict) -> None:
    msgs = result.get("messages", [])
    if not msgs:
        print("(пустой ответ)")
        return
    final = msgs[-1]
    content = getattr(final, "content", None)
    if isinstance(content, list):
        parts = []
        for c in content:
            if isinstance(c, dict) and c.get("type") == "text":
                parts.append(c.get("text", ""))
            else:
                parts.append(str(c))
        content = "\n".join(parts)
    print(content or "")


def _print_inbox_report(report: dict[str, Any], dry_run: bool) -> None:
    prefix = "Проверка завершена" if dry_run else "Импорт завершён"
    print(f"{prefix}. Найдено входящих файлов: {report.get('scanned', 0)}.")
    imported = report.get("imported", [])
    if imported:
        print("\nОбработанные файлы:")
        for item in imported:
            print(f"  {item['source']}")
            for destination in item.get("destinations", []):
                verb = "будет сохранён" if dry_run else "сохранён"
                print(f"    - {verb}: {destination}")
    failed = report.get("failed", [])
    if failed:
        print("\nОшибки:")
        for item in failed:
            print(f"  - {item['source']}: {item['error']}")
    registry = report.get("registry", [])
    if registry:
        labels = {"created": "новая запись", "renewed": "продление", "updated": "обновлена"}
        print("\nИзменения реестра:")
        for item in registry:
            print(
                f"  - строка {item['row']}: {labels.get(item['action'], item['action'])}; "
                f"CN={item.get('cn') or '(не указан)'}, файлов: {item['items']}"
            )
            removed = item.get("removed_expired_rows", [])
            if removed:
                rows = ", ".join(str(row) for row in removed)
                print(f"    удалены истёкшие строки с тем же CN: {rows}")
    if not imported and not failed:
        print("Новых файлов нет.")


def _print_config_summary() -> None:
    print("── Конфигурация ──────────────────────────────────────────────")
    print(f"  Реестр:      {CONFIG['registry']['path']}")
    print(f"  Лист:        {CONFIG['registry']['sheet']}")
    roots = CONFIG["certificates"]["roots"] or []
    if roots:
        print(f"  Roots ({len(roots)}):")
        for r in roots:
            print(f"    - {r}")
    else:
        print("  Roots:       (не заданы)")
    print(f"  Модель:      {CONFIG['ollama']['model']}")
    print(f"  Ollama:      {CONFIG['ollama']['base_url']}")
    print(f"  dry_run:     {DRY_RUN}")
    print("──────────────────────────────────────────────────────────────\n")


def main() -> int:
    global DRY_RUN, CONFIG

    parser = argparse.ArgumentParser(description="SSL/CSR Registry Agent (Ollama)")
    parser.add_argument("--config", default=None,
                        help="Путь к YAML-конфигу (по умолчанию config.local.yaml). "
                             "Также читается из REGISTRY_CONFIG.")
    parser.add_argument("--model", default=None,
                        help="Имя модели в Ollama (перекрывает config)")
    parser.add_argument("--base-url", default=None,
                        help="Адрес Ollama (перекрывает config)")
    parser.add_argument("--registry", default=None,
                        help="Путь к файлу реестра (перекрывает config)")
    parser.add_argument("--sheet", default=None,
                        help="Имя листа реестра (перекрывает config)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Не сохранять изменения в реестр")
    parser.add_argument("--no-dry-run", action="store_true",
                        help="Принудительно выключить dry-run")
    parser.add_argument("--stream", action="store_true",
                        help="Печатать прогресс шагов агента")
    parser.add_argument("--print-config", action="store_true",
                        help="Показать конфигурацию и выйти")
    parser.add_argument("--process-inbox", action="store_true",
                        help="Один раз обработать новые файлы из inbox.path")
    parser.add_argument("--watch-inbox", action="store_true",
                        help="Постоянно следить за inbox.path")
    parser.add_argument("--watch-interval", type=float, default=10.0,
                        help="Интервал проверки inbox.path в секундах")
    parser.add_argument("query", nargs="*", help="Запрос на естественном языке")
    args = parser.parse_args()

    CONFIG = load_config(args.config)

    if args.model:
        CONFIG["ollama"]["model"] = args.model
    if args.base_url:
        CONFIG["ollama"]["base_url"] = args.base_url
    if args.registry:
        CONFIG["registry"]["path"] = args.registry
    if args.sheet:
        CONFIG["registry"]["sheet"] = args.sheet

    if args.dry_run:
        DRY_RUN = True
    elif args.no_dry_run:
        DRY_RUN = False
    else:
        DRY_RUN = bool(CONFIG["agent"]["dry_run"])

    if args.print_config:
        _print_config_summary()
        return 0

    if DRY_RUN:
        print("⚠  Режим dry-run: изменения в реестр сохраняться НЕ будут.\n")

    _print_config_summary()

    if args.process_inbox or args.watch_inbox:
        from certificate_inbox import InboxImporter

        llm = ChatOllama(
            model=CONFIG["ollama"]["model"],
            base_url=CONFIG["ollama"]["base_url"],
            temperature=float(CONFIG["ollama"]["temperature"]),
            num_ctx=int(CONFIG["ollama"]["num_ctx"]),
        )
        importer = InboxImporter(
            CONFIG, OPENSSL, _run_text, _run_bytes,
            _parse_x509, _parse_csr, _parse_key, llm, DRY_RUN,
        )
        while True:
            _print_inbox_report(importer.process_once(), DRY_RUN)
            if not args.watch_inbox:
                return 0
            time.sleep(max(args.watch_interval, 1.0))

    agent = build_agent(
        model=CONFIG["ollama"]["model"],
        base_url=CONFIG["ollama"]["base_url"],
        temperature=float(CONFIG["ollama"]["temperature"]),
        num_ctx=int(CONFIG["ollama"]["num_ctx"]),
    )

    if args.query:
        _run_once(agent, " ".join(args.query), stream=args.stream)
        return 0

    print("Интерактивный режим. Ctrl+D / 'exit' для выхода.\n")
    try:
        while True:
            try:
                line = input(">>> ").strip()
            except EOFError:
                print()
                break
            if not line:
                continue
            if line.lower() in {"exit", "quit", ":q"}:
                break
            _run_once(agent, line, stream=args.stream)
    except KeyboardInterrupt:
        print()
    return 0


def _run_once(agent, query: str, stream: bool = False) -> None:
    inputs = {"messages": [{"role": "user", "content": query}]}
    if stream:
        last_content = None
        for event in agent.stream(inputs, stream_mode="values"):
            msgs = event.get("messages", [])
            if not msgs:
                continue
            m = msgs[-1]
            content = getattr(m, "content", None)
            if content and content != last_content:
                last_content = content
        if last_content:
            print(last_content)
        print()
    else:
        result = agent.invoke(inputs)
        _print_result(result)
        print()


if __name__ == "__main__":
    sys.exit(main())
