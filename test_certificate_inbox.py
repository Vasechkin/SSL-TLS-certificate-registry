from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from openpyxl import Workbook, load_workbook

import cert_registry_agent as agent
from certificate_inbox import InboxImporter


HEADERS = [
    "№", "Категория", "Контур", "Назначение", "Связь", "Комплектность",
    "CN", "Организация", "Субъект", "Издатель", "Действует с",
    "Действует до", "Дней до окончания", "Статус", "УЦ (CA)",
    "Пути запросов", "Пути сертификатов", "Пути ключей", "Серийный номер",
    "SHA-256 сертификата", "SHA-256 открытого ключа", "SAN",
]


class FakeResponse:
    content = json.dumps({
        "category": "TEST", "environment": "TEST", "purpose": "Server",
        "folder": "example.org", "basename": "example.org",
    })


class FakeLlm:
    def invoke(self, _prompt):
        return FakeResponse()


def run_bytes(cmd, timeout=30, input_data=None):
    result = subprocess.run(cmd, input=input_data, capture_output=True, timeout=timeout)
    return result.returncode, result.stdout, result.stderr


class InboxImporterTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.inbox = self.root / "in"
        self.inbox.mkdir()
        self.registry = self.root / "registry.xlsx"
        wb = Workbook()
        ws = wb.active
        ws.title = "Реестр"
        ws.append(["Тестовый реестр"])
        ws.append(HEADERS)
        wb.save(self.registry)
        wb.close()
        self.config = {
            "registry": {"path": str(self.registry), "sheet": "Реестр"},
            "certificates": {"roots": [str(self.root / "store")]},
            "inbox": {
                "path": str(self.inbox),
                "processed": str(self.inbox / "processed"),
                "failed": str(self.inbox / "failed"),
                "destinations": {
                    "certificate": str(self.root / "store" / "certificates"),
                    "csr": str(self.root / "store" / "csr"),
                    "key": str(self.root / "store" / "keys"),
                },
            },
        }

    def tearDown(self):
        self.temp.cleanup()

    def make_bundle(self, name: str, serial: int) -> None:
        key = self.root / f"{name}.key"
        csr = self.root / f"{name}.csr"
        cert = self.root / f"{name}.pem"
        subprocess.run([
            agent.OPENSSL, "req", "-new", "-newkey", "rsa:2048", "-nodes",
            "-keyout", str(key), "-out", str(csr), "-subj", "/CN=example.org/O=Example",
        ], check=True, capture_output=True)
        subprocess.run([
            agent.OPENSSL, "x509", "-req", "-in", str(csr), "-signkey", str(key),
            "-set_serial", str(serial), "-days", "365", "-out", str(cert),
        ], check=True, capture_output=True)
        (self.inbox / f"{name}.txt").write_bytes(
            cert.read_bytes() + csr.read_bytes() + key.read_bytes()
        )

    def importer(self):
        return InboxImporter(
            self.config, agent.OPENSSL, agent._run_text, run_bytes,
            agent._parse_x509, agent._parse_csr, agent._parse_key, FakeLlm(),
        )

    def test_imports_bundle_and_removes_expired_cn_row_on_renewal(self):
        self.make_bundle("first", 1)
        first = self.importer().process_once()
        self.assertEqual(first["registry"][0]["action"], "created")
        self.assertEqual(len(first["imported"][0]["destinations"]), 3)

        wb = load_workbook(self.registry)
        ws = wb["Реестр"]
        ws.cell(3, HEADERS.index("Статус") + 1, "Истёк")
        wb.save(self.registry)
        wb.close()

        self.make_bundle("renewal", 2)
        second = self.importer().process_once()
        self.assertEqual(second["registry"][0]["action"], "renewed")
        self.assertEqual(second["registry"][0]["removed_expired_rows"], [3])

        wb = load_workbook(self.registry, read_only=True, data_only=True)
        ws = wb["Реестр"]
        self.assertEqual(ws.max_row, 3)
        self.assertEqual(ws.cell(3, HEADERS.index("Комплектность") + 1).value, "Полный комплект")
        self.assertEqual(ws.cell(3, HEADERS.index("Серийный номер") + 1).value, "02")
        wb.close()


if __name__ == "__main__":
    unittest.main()
