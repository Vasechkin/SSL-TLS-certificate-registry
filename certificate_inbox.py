"""Batch importer for certificate material dropped into an inbox directory."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import time
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from openpyxl import load_workbook


PEM_BLOCK_RE = re.compile(
    rb"-----BEGIN ([A-Z0-9 ]+)-----.*?-----END \1-----\s*", re.DOTALL
)
TYPE_BY_LABEL = {
    "CERTIFICATE": "certificate",
    "CERTIFICATE REQUEST": "csr",
    "NEW CERTIFICATE REQUEST": "csr",
    "PRIVATE KEY": "key",
    "RSA PRIVATE KEY": "key",
    "EC PRIVATE KEY": "key",
    "ENCRYPTED PRIVATE KEY": "key",
}
EXT_BY_TYPE = {"certificate": ".pem", "csr": ".csr", "key": ".key"}
PATH_HEADERS = {
    "certificate": "Пути сертификатов",
    "csr": "Пути запросов",
    "key": "Пути ключей",
}


@dataclass
class Material:
    kind: str
    data: bytes
    source: str
    metadata: dict[str, Any]
    public_key_sha256: str = ""
    destination: Optional[Path] = None
    package_key: str = ""
    payload: Optional[bytes] = None


def _slug(value: str, fallback: str = "material") -> str:
    value = value.strip().lower()
    value = re.sub(r"[^a-zа-яё0-9._-]+", "_", value, flags=re.IGNORECASE)
    value = re.sub(r"[._-]{2,}", "_", value).strip("._-")
    return value[:80] or fallback


def _extract_cn(subject: str) -> str:
    match = re.search(r"(?:^|[,/])\s*CN\s*=\s*([^,/]+)", subject, re.IGNORECASE)
    return match.group(1).strip() if match else ""


def _extract_org(subject: str) -> str:
    match = re.search(r"(?:^|[,/])\s*O\s*=\s*([^,/]+)", subject, re.IGNORECASE)
    return match.group(1).strip() if match else ""


def _certificate_dates(metadata: dict[str, Any]) -> tuple[Any, Any, Any, str]:
    def parse(value: str) -> Optional[datetime]:
        for pattern in ("%b %d %H:%M:%S %Y %Z", "%Y-%m-%d %H:%M:%S"):
            try:
                return datetime.strptime(value, pattern).replace(tzinfo=timezone.utc)
            except ValueError:
                continue
        return None

    start = parse(str(metadata.get("not_before", "")))
    end = parse(str(metadata.get("not_after", "")))
    if not end:
        return metadata.get("not_before", ""), metadata.get("not_after", ""), "", "Неизвестно"
    days = (end - datetime.now(timezone.utc)).days
    status = "Истёк" if days < 0 else "До 30 дней" if days <= 30 else "31–90 дней" if days <= 90 else "Действует"
    return start.replace(tzinfo=None) if start else "", end.replace(tzinfo=None), days, status


def _public_key_hash(
    path: Path,
    kind: str,
    run_bytes: Callable[[list[str]], tuple[int, bytes, bytes]],
    openssl: str,
) -> str:
    if kind == "certificate":
        first = [openssl, "x509", "-in", str(path), "-pubkey", "-noout"]
    elif kind == "csr":
        first = [openssl, "req", "-in", str(path), "-pubkey", "-noout"]
    else:
        first = [openssl, "pkey", "-in", str(path), "-pubout"]
    code, pem, _ = run_bytes(first)
    if code != 0 or not pem:
        return ""
    code, der, _ = run_bytes([openssl, "pkey", "-pubin", "-outform", "DER"], input_data=pem)
    return hashlib.sha256(der).hexdigest().upper() if code == 0 and der else ""


def _split_input(path: Path) -> list[tuple[str, bytes, str]]:
    data = path.read_bytes()
    blocks = []
    for index, match in enumerate(PEM_BLOCK_RE.finditer(data), start=1):
        label = match.group(1).decode("ascii", "replace")
        kind = TYPE_BY_LABEL.get(label)
        if kind:
            blocks.append((kind, match.group(0), f"{path.name}#pem{index}"))
    return blocks


def _safe_archive_members(path: Path, max_bytes: int) -> Iterable[tuple[str, bytes]]:
    with zipfile.ZipFile(path) as archive:
        total = 0
        for info in archive.infolist():
            if info.is_dir() or info.file_size > max_bytes:
                continue
            total += info.file_size
            if total > max_bytes:
                raise ValueError(f"archive is larger than {max_bytes} bytes")
            yield info.filename, archive.read(info)


class InboxImporter:
    def __init__(
        self,
        config: dict[str, Any],
        openssl: str,
        run_text: Callable[[list[str]], tuple[int, str, str]],
        run_bytes: Callable[..., tuple[int, bytes, bytes]],
        parse_certificate: Callable[[str], dict[str, Any]],
        parse_csr: Callable[[str], dict[str, Any]],
        parse_key: Callable[[str], dict[str, Any]],
        llm: Any,
        dry_run: bool = False,
    ) -> None:
        self.config = config
        self.settings = config.get("inbox", {})
        self.openssl = openssl
        self.run_text = run_text
        self.run_bytes = run_bytes
        self.parsers = {
            "certificate": parse_certificate,
            "csr": parse_csr,
            "key": parse_key,
        }
        self.llm = llm
        self.dry_run = dry_run
        self.inbox = Path(self.settings.get("path", "in")).expanduser()
        self.processed = Path(self.settings.get("processed", self.inbox / "processed")).expanduser()
        self.failed = Path(self.settings.get("failed", self.inbox / "failed")).expanduser()
        self.max_file_bytes = int(self.settings.get("max_file_bytes", 20 * 1024 * 1024))

    def _destination_root(self, kind: str) -> Path:
        destinations = self.settings.get("destinations", {})
        configured = destinations.get(kind)
        if configured:
            return Path(configured).expanduser()
        roots = self.config.get("certificates", {}).get("roots") or []
        if isinstance(roots, str):
            roots = [roots]
        if not roots:
            raise ValueError(f"inbox.destinations.{kind} is not configured")
        return Path(roots[0]).expanduser() / {"certificate": "certificates", "csr": "csr", "key": "keys"}[kind]

    def _analyze_bytes(self, kind: str, data: bytes, source: str, temp_dir: Path,
                       payload: Optional[bytes] = None) -> Material:
        suffix = EXT_BY_TYPE[kind]
        temp_path = temp_dir / f"item-{hashlib.sha256(data).hexdigest()[:16]}{suffix}"
        temp_path.write_bytes(data)
        metadata = self.parsers[kind](str(temp_path))
        if metadata.get("error"):
            raise ValueError(f"{source}: {metadata['error']}")
        public_hash = _public_key_hash(temp_path, kind, self.run_bytes, self.openssl)
        return Material(kind, data, source, metadata, public_hash, payload=payload)

    def _classify_whole_file(self, path: Path, temp_dir: Path) -> Optional[Material]:
        data = path.read_bytes()
        for kind in ("certificate", "csr", "key"):
            try:
                return self._analyze_bytes(kind, data, path.name, temp_dir)
            except ValueError:
                continue
        return None

    def _materials_from_file(self, path: Path, temp_dir: Path) -> list[Material]:
        if path.stat().st_size > self.max_file_bytes:
            raise ValueError(f"file is larger than {self.max_file_bytes} bytes")
        raw_items: list[tuple[str, bytes, str]] = []
        if path.suffix.lower() in {".p7b", ".p7c"}:
            for inform in ("PEM", "DER"):
                code, output, _ = self.run_bytes([
                    self.openssl, "pkcs7", "-in", str(path), "-inform", inform,
                    "-print_certs",
                ])
                if code == 0:
                    for index, match in enumerate(PEM_BLOCK_RE.finditer(output), start=1):
                        if match.group(1) == b"CERTIFICATE":
                            raw_items.append(("certificate", match.group(0), f"{path.name}#cert{index}"))
                    break
        elif zipfile.is_zipfile(path):
            for member, data in _safe_archive_members(path, self.max_file_bytes):
                matches = []
                for index, match in enumerate(PEM_BLOCK_RE.finditer(data), start=1):
                    kind = TYPE_BY_LABEL.get(match.group(1).decode("ascii", "replace"))
                    if kind:
                        matches.append((kind, match.group(0), f"{path.name}::{member}#pem{index}"))
                raw_items.extend(matches)
        else:
            raw_items = _split_input(path)
        if raw_items:
            preserve_container = (
                not zipfile.is_zipfile(path)
                and len(raw_items) > 1
                and len({item[0] for item in raw_items}) == 1
            )
            payload = path.read_bytes() if preserve_container else None
            return [self._analyze_bytes(*item, temp_dir, payload=payload) for item in raw_items]
        whole = self._classify_whole_file(path, temp_dir)
        return [whole] if whole else []

    def _registry_context(self, cn: str) -> list[dict[str, str]]:
        if not cn:
            return []
        path = Path(self.config["registry"]["path"]).expanduser()
        wb = load_workbook(path, read_only=True, data_only=True)
        try:
            ws = wb[self.config["registry"]["sheet"]]
            rows = ws.iter_rows(values_only=True)
            headers: dict[str, int] = {}
            for row in rows:
                if "CN" in row and "Пути сертификатов" in row:
                    headers = {str(value): index for index, value in enumerate(row) if value}
                    break
            result = []
            for row in rows:
                if str(row[headers["CN"]] or "").lower() != cn.lower():
                    continue
                result.append({
                    name: str(row[headers[name]] or "")
                    for name in (
                        "Категория", "Контур", "Назначение", "Пути запросов",
                        "Пути сертификатов", "Пути ключей",
                    )
                })
            return result[-3:]
        finally:
            wb.close()

    def _ask_model(self, material: Material) -> dict[str, str]:
        safe_metadata = {k: v for k, v in material.metadata.items() if k not in {"path", "input_path"}}
        cn = _extract_cn(str(material.metadata.get("subject", "")))
        registry_context = self._registry_context(cn)
        prompt = (
            "Ты классифицируешь криптографический материал для реестра. "
            "Верни только JSON с ключами category, environment, purpose, folder, basename. "
            "folder и basename должны быть короткими безопасными именами без / и \\. "
            "Если в контексте реестра есть тот же CN, сохрани его категорию, контур, "
            "назначение и каталог: это продление. Не выдумывай сведения: при нехватке "
            "данных используй 'Не указан'.\n"
            f"Тип: {material.kind}\nМетаданные: {json.dumps(safe_metadata, ensure_ascii=False)}\n"
            f"Контекст реестра: {json.dumps(registry_context, ensure_ascii=False)}"
        )
        try:
            response = self.llm.invoke(prompt)
            content = getattr(response, "content", response)
            if isinstance(content, list):
                content = "".join(str(x.get("text", "")) if isinstance(x, dict) else str(x) for x in content)
            match = re.search(r"\{.*\}", str(content), re.DOTALL)
            value = json.loads(match.group(0) if match else str(content))
            return {k: str(value.get(k, "")) for k in ("category", "environment", "purpose", "folder", "basename")}
        except Exception:
            return {}

    def _existing_parent(self, material: Material, cn: str = "") -> Optional[Path]:
        cn = cn or _extract_cn(str(material.metadata.get("subject", "")))
        contexts = self._registry_context(cn)
        if not contexts:
            return None
        raw = contexts[-1].get(PATH_HEADERS[material.kind], "")
        if not raw:
            return None
        stored = raw.splitlines()[0].split("::", 1)[0].split("#", 1)[0]
        path = Path(stored)
        roots = [Path(x).expanduser().resolve() for x in self.config.get("certificates", {}).get("roots", [])]
        candidates = [path] if path.is_absolute() else []
        for root in roots:
            candidates.extend((root / path, root.parent / path))
        for candidate in candidates:
            parent = candidate.parent.resolve()
            if parent.exists() and any(parent == root or root in parent.parents for root in roots):
                return parent
        return None

    def _choose_destination(self, material: Material, decision: dict[str, str]) -> Path:
        cn = _extract_cn(str(material.metadata.get("subject", "")))
        source_name = material.source.split("::")[-1].split("#", 1)[0]
        source_path = Path(source_name)
        source_stem = _slug(source_path.stem, _slug(cn, material.kind))
        renewal_date = decision.get("_renewal_date", "")
        block_match = re.search(r"#(?:pem|cert)(\d+)$", material.source)
        block_suffix = (
            f"_{block_match.group(1)}"
            if block_match and int(decision.get("_source_count", "1")) > 1 and material.payload is None
            else ""
        )
        basename = f"{source_stem}_{renewal_date}{block_suffix}" if renewal_date else f"{source_stem}{block_suffix}"
        folder = _slug(decision.get("folder", ""), _slug(cn, "unclassified"))
        configured_root = self._destination_root(material.kind).resolve()
        package_parent = decision.get("_package_parent", "")
        existing_parent = Path(package_parent) if package_parent else self._existing_parent(material, decision.get("_cn", ""))
        root = existing_parent or configured_root
        extension = EXT_BY_TYPE[material.kind]
        if source_path.suffix.lower() in {".pem", ".crt", ".cer", ".csr", ".req", ".key", ".p7b", ".p7c"}:
            extension = source_path.suffix.lower()
        if material.kind == "certificate" and not material.data.lstrip().startswith(b"-----BEGIN"):
            extension = ".cer"
        if existing_parent:
            candidate = (root / f"{basename}{extension}").resolve()
        else:
            candidate = (root / folder / f"{basename}{extension}").resolve()
        allowed_roots = [configured_root] + [
            Path(x).expanduser().resolve()
            for x in self.config.get("certificates", {}).get("roots", [])
        ]
        if not any(candidate.parent == allowed or allowed in candidate.parents for allowed in allowed_roots):
            raise ValueError("model proposed an unsafe destination")
        payload = material.payload or material.data
        if candidate.exists() and hashlib.sha256(candidate.read_bytes()).digest() != hashlib.sha256(payload).digest():
            candidate = candidate.with_name(f"{candidate.stem}_{hashlib.sha256(payload).hexdigest()[:8]}{candidate.suffix}")
        return candidate

    @staticmethod
    def _relative_registry_path(path: Path, roots: list[Path]) -> str:
        for root in roots:
            try:
                return str(path.relative_to(root.parent))
            except ValueError:
                continue
        return str(path)

    def _update_registry(self, materials: list[Material], decisions: dict[int, dict[str, str]]) -> list[dict[str, Any]]:
        registry_path = Path(self.config["registry"]["path"]).expanduser()
        sheet_name = self.config["registry"]["sheet"]
        wb = load_workbook(registry_path)
        changes: list[dict[str, Any]] = []
        try:
            ws = wb[sheet_name]
            header_row = next(
                i for i, row in enumerate(ws.iter_rows(values_only=True), start=1)
                if "CN" in row and "Пути сертификатов" in row
            )
            headers = {str(cell.value): cell.column for cell in ws[header_row] if cell.value}
            roots = [Path(x).expanduser() for x in self.config.get("certificates", {}).get("roots", [])]
            rows = list(range(header_row + 1, ws.max_row + 1))

            def cell(row: int, name: str) -> Any:
                return ws.cell(row, headers[name]).value

            def append_path(row: int, kind: str, value: str) -> None:
                col = headers[PATH_HEADERS[kind]]
                old = str(ws.cell(row, col).value or "")
                values = [x for x in old.splitlines() if x]
                if value not in values:
                    ws.cell(row, col, "\n".join(values + [value]))

            groups: dict[str, list[Material]] = {}
            for material in materials:
                key = material.package_key or material.public_key_sha256 or f"none:{id(material)}"
                groups.setdefault(key, []).append(material)

            for public_hash, group in groups.items():
                cert = next((m for m in group if m.kind == "certificate"), None)
                anchor = cert or group[0]
                cn = _extract_cn(str(anchor.metadata.get("subject", "")))
                fingerprint = str(anchor.metadata.get("sha256_fingerprint", ""))
                exact_row = next((r for r in rows if fingerprint and cell(r, "SHA-256 сертификата") == fingerprint), None)
                key_row = next((r for r in rows if public_hash and cell(r, "SHA-256 открытого ключа") == public_hash), None)
                # A new fingerprint is a new certificate row even when the same
                # key was reused. CSR/key-only imports may enrich an existing row.
                row = exact_row if cert else key_row
                action = "updated"

                if cert and row is None:
                    row = ws.max_row + 1
                    rows.append(row)
                    action = "renewed" if any(str(cell(r, "CN") or "").lower() == cn.lower() for r in rows[:-1]) else "created"
                elif row is None:
                    row = ws.max_row + 1
                    rows.append(row)
                    action = "created"

                decision = decisions.get(id(anchor), {})
                not_before, not_after, days_left, status = _certificate_dates(anchor.metadata)
                values = {
                    "№": max([int(cell(r, "№")) for r in rows[:-1] if str(cell(r, "№") or "").isdigit()] or [0]) + 1 if action in {"created", "renewed"} else cell(row, "№"),
                    "Категория": decision.get("category") or "Не указан",
                    "Контур": decision.get("environment") or "Не указан",
                    "Назначение": "Удостоверяющий центр" if anchor.metadata.get("is_ca") else decision.get("purpose") or "Не указан",
                    "CN": cn,
                    "Организация": _extract_org(str(anchor.metadata.get("subject", ""))),
                    "Субъект": anchor.metadata.get("subject", ""),
                    "Издатель": anchor.metadata.get("issuer", ""),
                    "Действует с": not_before,
                    "Действует до": not_after,
                    "Дней до окончания": days_left,
                    "Статус": status,
                    "Серийный номер": anchor.metadata.get("serial", ""),
                    "SHA-256 сертификата": fingerprint,
                    "SHA-256 открытого ключа": public_hash if not public_hash.startswith("none:") else "",
                    "SAN": anchor.metadata.get("san", ""),
                    "УЦ (CA)": "Да" if anchor.metadata.get("is_ca") else "Нет",
                }
                for name, value in values.items():
                    if name in headers and value not in (None, ""):
                        ws.cell(row, headers[name], value)
                kinds = {m.kind for m in group}
                ws.cell(row, headers["Связь"], " + ".join({"certificate": "Сертификат", "csr": "запрос", "key": "ключ"}[k] for k in ("certificate", "csr", "key") if k in kinds))
                ws.cell(row, headers["Комплектность"], "Полный комплект" if kinds == {"certificate", "csr", "key"} else "Неполный комплект")
                for material in group:
                    assert material.destination is not None
                    append_path(row, material.kind, self._relative_registry_path(material.destination, roots))
                file_count = len({str(m.destination) for m in group})
                changes.append({"action": action, "row": row, "cn": cn, "items": file_count})

            # Once a replacement certificate has been imported, expired rows
            # for the same CN no longer belong in the operational registry.
            imported_rows = {
                str(change["cn"]).lower(): int(change["row"])
                for change in changes if change.get("cn")
            }
            expired_rows: list[tuple[int, str]] = []
            now = datetime.now(timezone.utc).replace(tzinfo=None)
            for row in rows:
                cn = str(cell(row, "CN") or "")
                imported_row = imported_rows.get(cn.lower())
                if not imported_row or row == imported_row:
                    continue
                status = str(cell(row, "Статус") or "").strip().lower()
                expires = cell(row, "Действует до")
                is_expired = status == "истёк"
                if isinstance(expires, datetime):
                    is_expired = is_expired or expires.replace(tzinfo=None) < now
                if is_expired:
                    expired_rows.append((row, cn))

            for row, _ in sorted(expired_rows, reverse=True):
                ws.delete_rows(row, 1)
            for change in changes:
                removed_before = sum(1 for row, _ in expired_rows if row < change["row"])
                change["row"] -= removed_before
                removed_for_cn = [row for row, cn in expired_rows if cn.lower() == str(change.get("cn", "")).lower()]
                if removed_for_cn:
                    change["action"] = "renewed"
                    change["removed_expired_rows"] = removed_for_cn

            if not self.dry_run:
                wb.save(registry_path)
            return changes
        finally:
            wb.close()

    def process_once(self) -> dict[str, Any]:
        self.inbox.mkdir(parents=True, exist_ok=True)
        sources = [p for p in sorted(self.inbox.iterdir()) if p.is_file()]
        report: dict[str, Any] = {"scanned": len(sources), "imported": [], "failed": []}
        if not sources:
            return report
        import tempfile
        with tempfile.TemporaryDirectory(prefix="cert-inbox-") as temp:
            temp_dir = Path(temp)
            all_materials: list[Material] = []
            source_materials: dict[Path, list[Material]] = {}
            for source in sources:
                try:
                    items = self._materials_from_file(source, temp_dir)
                    if not items:
                        raise ValueError("certificate, CSR or private key not found")
                    source_materials[source] = items
                    all_materials.extend(items)
                except Exception as exc:
                    report["failed"].append({"source": source.name, "error": str(exc)})
                    if not self.dry_run:
                        self.failed.mkdir(parents=True, exist_ok=True)
                        shutil.move(str(source), self.failed / source.name)

            grouped: dict[str, list[Material]] = {}
            for material in all_materials:
                key = material.public_key_sha256 or f"none:{id(material)}"
                grouped.setdefault(key, []).append(material)

            # Attach CA certificates to the leaf package by following
            # leaf.issuer -> CA.subject. This keeps an imported chain together.
            leaf_groups = [
                (key, group) for key, group in grouped.items()
                if {m.kind for m in group} & {"csr", "key"}
                and any(m.kind == "certificate" for m in group)
            ]
            for leaf_key, leaf_group in leaf_groups:
                wanted_issuers = {
                    str(m.metadata.get("issuer", ""))
                    for m in leaf_group if m.kind == "certificate"
                }
                changed = True
                while changed:
                    changed = False
                    for key, group in list(grouped.items()):
                        if key == leaf_key or group is leaf_group:
                            continue
                        certs = [m for m in group if m.kind == "certificate"]
                        if certs and any(str(cert.metadata.get("subject", "")) in wanted_issuers for cert in certs):
                            for cert in certs:
                                wanted_issuers.add(str(cert.metadata.get("issuer", "")))
                            leaf_group.extend(group)
                            del grouped[key]
                            changed = True
            for key, group in grouped.items():
                for material in group:
                    material.package_key = key

            decisions: dict[int, dict[str, str]] = {}
            for group in grouped.values():
                anchor = next(
                    (m for m in group if m.kind == "certificate" and not m.metadata.get("is_ca")),
                    next((m for m in group if m.kind == "certificate"), group[0]),
                )
                decision = self._ask_model(anchor)
                anchor_cn = _extract_cn(str(anchor.metadata.get("subject", "")))
                decision["_cn"] = anchor_cn
                existing_parent = self._existing_parent(anchor, anchor_cn)
                if existing_parent:
                    decision["_package_parent"] = str(existing_parent)
                end = _certificate_dates(anchor.metadata)[1]
                if isinstance(end, datetime):
                    decision["_renewal_date"] = end.strftime("%Y%m%d")
                source_counts: dict[str, int] = {}
                for material in group:
                    source = material.source.split("#", 1)[0]
                    source_counts[source] = source_counts.get(source, 0) + 1
                for material in group:
                    item_decision = dict(decision)
                    item_decision["_source_count"] = str(source_counts[material.source.split("#", 1)[0]])
                    decisions[id(material)] = item_decision
            for material in all_materials:
                material.destination = self._choose_destination(material, decisions[id(material)])
                if not self.dry_run:
                    material.destination.parent.mkdir(parents=True, exist_ok=True)
                    payload = material.payload or material.data
                    if not material.destination.exists():
                        material.destination.write_bytes(payload)

            if all_materials:
                report["registry"] = self._update_registry(all_materials, decisions)
            for source, items in source_materials.items():
                report["imported"].append({
                    "source": source.name,
                    "destinations": list(dict.fromkeys(str(m.destination) for m in items)),
                })
                if not self.dry_run:
                    self.processed.mkdir(parents=True, exist_ok=True)
                    target = self.processed / source.name
                    if target.exists():
                        target = target.with_name(f"{target.stem}_{int(time.time())}{target.suffix}")
                    shutil.move(str(source), target)
        return report
