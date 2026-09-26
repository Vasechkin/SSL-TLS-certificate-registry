"""
Ассистент по управлению реестром сертификатов, ключей и CSR.

Возможности:
  - анализ X.509 сертификатов (PEM/DER/CRT/CER) через openssl;
  - анализ CSR (.csr, .req) через openssl;
  - безопасный анализ закрытых ключей (только метаданные);
  - поиск файлов в директориях;
  - чтение/запись реестра в Excel (.xlsx) через openpyxl;
  - всё через локальную LLM в Ollama с поддержкой tool calling.

Безопасность: содержимое закрытых ключей НИКОГДА не выводится в модель.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Optional

from langchain_core.tools import tool
from langchain_ollama import ChatOllama
from langgraph.prebuilt import create_react_agent

try:
    from openpyxl import load_workbook
    from openpyxl.utils import column_index_from_string, get_column_letter
except ImportError:
    load_workbook = None  # проверим позже


# ─────────────────────────────────────────────────────────────────────────────
# Глобальное состояние
# ─────────────────────────────────────────────────────────────────────────────

OPENSSL = shutil.which("openssl") or "openssl"
DRY_RUN = False  # переключается флагом --dry-run

SYSTEM_PROMPT = """Ты — ассистент по управлению реестром сертификатов, ключей и CSR.
Работаешь с локальными файлами (PEM, CRT, CER, CSR, KEY) и таблицей реестра (Excel).

Правила:
1. Для анализа сертификата ВСЕГДА вызывай parse_certificate.
2. Для анализа CSR — parse_csr.
3. Для анализа ключа — parse_private_key (он вернёт только метаданные,
   содержимое закрытого ключа тебе недоступно — так и должно быть).
4. Файлы ищи через find_files, реестры — через find_registry_files.
5. Изменения в реестр вноси ТОЛЬКО через update_registry_cell или add_registry_row.
   Перед записью сначала прочитай реестр (read_registry) — узнай номера строк и колонок.
6. Отвечай на русском, кратко, по делу. Приводи конкретные значения
   (subject, issuer, not_before, not_after, serial, SHA-256 отпечаток).
7. Если чего-то не хватает (пути, имени листа, номера строки) — сначала уточни
   у пользователя, потом действуй.
"""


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


def _run_bytes(cmd: list[str], timeout: int = 30) -> tuple[int, bytes, bytes]:
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout)
        return p.returncode, p.stdout, p.stderr
    except Exception as e:
        return -1, b"", str(e).encode()


def _x509_raw(path: str, inform: str, extra: list[str]) -> Optional[str]:
    code, out, _ = _run_text([OPENSSL, "x509", "-in", path, "-inform", inform,
                              "-noout", *extra])
    return out if code == 0 else None


def _parse_x509(path: str) -> dict:
    p = Path(path).expanduser()
    if not p.exists():
        return {"error": f"file not found: {p}"}

    for inform in ("PEM", "DER"):
        base = _x509_raw(str(p), inform,
                         ["-subject", "-issuer", "-dates", "-serial",
                          "-fingerprint", "-sha256"])
        if base is None:
            continue

        result: dict[str, Any] = {"path": str(p), "format": inform}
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

    return {"error": "openssl x509 не смог разобрать файл (не PEM/DER?)"}


def _parse_csr(path: str) -> dict:
    p = Path(path).expanduser()
    if not p.exists():
        return {"error": f"file not found: {p}"}

    code, out, err = _run_text(
        [OPENSSL, "req", "-in", str(p), "-noout", "-subject", "-verify"]
    )
    if code != 0:
        return {"path": str(p), "error": err.strip()[:300] or "openssl req failed"}

    result: dict[str, Any] = {"path": str(p)}
    for line in out.splitlines():
        line = line.strip()
        if line.startswith("subject="):
            result["subject"] = line.split("=", 1)[1].strip()
        elif line.startswith("verify OK") or "verify OK" in line:
            result["signature"] = "OK"

    # SAN из CSR (атрибут extensions)
    code, out, _ = _run_text(
        [OPENSSL, "req", "-in", str(p), "-noout", "-text"]
    )
    if code == 0:
        m = None
        for line in out.splitlines():
            if "Subject Alternative Name" in line:
                m = line.split(":", 1)[1].strip()
        if m:
            result["san"] = m

    return result


def _parse_key(path: str) -> dict:
    p = Path(path).expanduser()
    if not p.exists():
        return {"error": f"file not found: {p}"}

    result: dict[str, Any] = {"path": str(p)}

    # Проверка валидности без раскрытия содержимого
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

    # SHA-256 публичной части ключа (безопасно)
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
    Возвращает subject, issuer, not_before, not_after, serial, sha256_fingerprint,
    SAN, basicConstraints, is_ca. Ничего не пишет на диск."""
    return _parse_x509(path)


@tool
def parse_csr(path: str) -> dict:
    """Разобрать CSR/PKCS#10 (.csr, .req). Возвращает subject, SAN, статус подписи."""
    return _parse_csr(path)


@tool
def parse_private_key(path: str) -> dict:
    """Проверить закрытый ключ (RSA/EC/Ed25519). Возвращает только метаданные:
    алгоритм, статус, SHA-256 публичной части. Содержимое ключа не раскрывается."""
    return _parse_key(path)


@tool
def find_files(directory: str, extensions: Optional[list[str]] = None) -> list[str]:
    """Найти файлы в каталоге (рекурсивно).
    extensions — например ['.csr', '.pem', '.crt', '.cer', '.key'].
    Если не указать — вернёт файлы с типичными расширениями."""
    root = Path(directory).expanduser()
    if not root.exists() or not root.is_dir():
        return [f"error: not a directory: {root}"]
    if not extensions:
        extensions = [".csr", ".req", ".pem", ".crt", ".cer", ".key", ".p7b", ".xlsx"]
    exts = {e.lower() for e in extensions}
    found: list[str] = []
    for p in root.rglob("*"):
        if p.is_file() and p.suffix.lower() in exts:
            found.append(str(p))
    return sorted(found)


@tool
def find_registry_files(directory: str) -> list[str]:
    """Найти файлы реестра (*.xlsx) в каталоге рекурсивно."""
    root = Path(directory).expanduser()
    if not root.exists():
        return [f"error: not found: {root}"]
    return sorted(str(p) for p in root.rglob("*.xlsx"))


def _require_openpyxl() -> Optional[str]:
    if load_workbook is None:
        return "openpyxl не установлен: pip install openpyxl"
    return None


@tool
def read_registry(path: str, sheet: Optional[str] = None, max_rows: int = 30) -> dict:
    """Прочитать лист Excel-реестра.
    Возвращает sheet_names, headers (строка заголовков), rows (первые max_rows строк
    с указанием номера строки). Используй для поиска нужной строки/колонки."""
    err = _require_openpyxl()
    if err:
        return {"error": err}
    p = Path(path).expanduser()
    if not p.exists():
        return {"error": f"file not found: {p}"}

    wb = load_workbook(p, read_only=True, data_only=True)
    try:
        sheet_name = sheet or wb.sheetnames[0]
        if sheet_name not in wb.sheetnames:
            return {"error": f"sheet not found: {sheet_name}",
                    "sheet_names": wb.sheetnames}
        ws = wb[sheet_name]

        rows_iter = ws.iter_rows(values_only=True)
        # Найдём строку с реальными заголовками — обычно первые 1-5 строк это шапки.
        all_rows = list(rows_iter)
        header_row_idx = 0
        headers: list[str] = []
        for i, row in enumerate(all_rows[:10]):
            non_empty = [c for c in row if c not in (None, "")]
            if len(non_empty) >= 3:
                header_row_idx = i
                headers = [str(c) if c is not None else "" for c in row]
                break

        sample: list[dict] = []
        for i, row in enumerate(all_rows[header_row_idx + 1: header_row_idx + 1 + max_rows],
                                start=header_row_idx + 2):
            cells = list(row) + [None] * (len(headers) - len(row))
            sample.append({
                "row": i,
                "values": [str(v) if v is not None else "" for v in cells[:len(headers)]],
            })

        return {
            "path": str(p),
            "sheet": sheet_name,
            "sheet_names": wb.sheetnames,
            "header_row": header_row_idx + 1,
            "headers": headers,
            "rows": sample,
        }
    finally:
        wb.close()


@tool
def update_registry_cell(path: str, sheet: str, row: int, column: str, value: str) -> dict:
    """Обновить одну ячейку в реестре.
    column — буква столбца (A, B, ...), row — номер строки (1-based).
    В режиме --dry-run изменения не сохраняются."""
    err = _require_openpyxl()
    if err:
        return {"error": err}
    if DRY_RUN:
        return {"dry_run": True, "would_set": f"{sheet}!{column}{row} = {value!r}"}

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
def add_registry_row(path: str, sheet: str, values: list[str]) -> dict:
    """Добавить новую строку в конец листа реестра.
    values — список значений по порядку колонок (A, B, C, ...).
    В режиме --dry-run изменения не сохраняются."""
    err = _require_openpyxl()
    if err:
        return {"error": err}
    if DRY_RUN:
        return {"dry_run": True, "would_append_to": f"{sheet}",
                "values": values}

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
    find_files,
    find_registry_files,
    read_registry,
    update_registry_cell,
    add_registry_row,
]


def build_agent(model: str, base_url: str, temperature: float = 0.0):
    llm = ChatOllama(
        model=model,
        base_url=base_url,
        temperature=temperature,
        num_ctx=8192,
    )
    return create_react_agent(llm, TOOLS, prompt=SYSTEM_PROMPT)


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
        # некоторые модели возвращают блоки
        parts = []
        for c in content:
            if isinstance(c, dict) and c.get("type") == "text":
                parts.append(c.get("text", ""))
            else:
                parts.append(str(c))
        content = "\n".join(parts)
    print(content or "")


def main() -> int:
    global DRY_RUN

    parser = argparse.ArgumentParser(description="SSL/CSR Registry Agent (Ollama)")
    parser.add_argument("--model", default=os.environ.get("REGISTRY_MODEL", "t-tech/T-lite-it-2.1:q8_0"),
                        help="Имя модели в Ollama (по умолчанию t-lite-it-2.1)")
    parser.add_argument("--base-url", default=os.environ.get("OLLAMA_HOST", "http://localhost:11434"),
                        help="Адрес Ollama")
    parser.add_argument("--registry", default="IPS_requests_and_certificates.xlsx",
                        help="Путь к файлу реестра (подсказка для модели)")
    parser.add_argument("--sheet", default="Реестр",
                        help="Имя листа реестра (подсказка для модели)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Не сохранять изменения в реестр")
    parser.add_argument("--stream", action="store_true",
                        help="Печатать прогресс шагов агента")
    parser.add_argument("query", nargs="*", help="Запрос на естественном языке")
    args = parser.parse_args()

    DRY_RUN = args.dry_run
    if DRY_RUN:
        print("⚠  Режим --dry-run: изменения в реестр сохраняться НЕ будут.\n")

    agent = build_agent(args.model, args.base_url)

    # Контекст о реестре — даём модели сразу
    context = (
        f"Текущий реестр: {args.registry}\n"
        f"Лист по умолчанию: {args.sheet}\n"
    )

    if args.query:
        query = context + " ".join(args.query)
        _run_once(agent, query, stream=args.stream)
        return 0

    # Интерактивный режим
    print("Интерактивный режим. Ctrl+D / 'exit' для выхода.\n")
    print(context)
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
            _run_once(agent, context + line, stream=args.stream)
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
