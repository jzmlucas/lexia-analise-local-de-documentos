"""Create/repair the fictional comparison case through the local LexIA API.

Run after `docker compose up -d`:
    python scripts/seed_demo_case.py
It never deletes or overwrites documents. It only uploads missing demo files.
"""
import base64
import os
from pathlib import Path

import httpx


def load_local_env() -> None:
    path = Path(".env")
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


load_local_env()
token = os.getenv("LEXIA_API_TOKEN", "")
if not token:
    raise SystemExit("LEXIA_API_TOKEN não encontrado. Configure o arquivo .env.")
base_url = os.getenv("LEXIA_BASE_URL", "http://127.0.0.1:8000").rstrip("/")
auth = base64.b64encode(f"lexia:{token}".encode()).decode()
client = httpx.Client(base_url=base_url, headers={"Authorization": f"Basic {auth}"},
                      timeout=httpx.Timeout(240.0))


def request(method: str, path: str, **kwargs):
    response = client.request(method, path, **kwargs)
    if response.is_error:
        try:
            detail = response.json().get("detail", response.text[:300])
        except ValueError:
            detail = response.text[:300]
        raise SystemExit(f"{method} {path}: HTTP {response.status_code}: {detail}")
    return response


case_name = "DEMO FICTÍCIO - Comparação contratual"
cases = request("GET", "/api/cases").json()
case = next((item for item in cases if item["name"] == case_name), None)
if case is None:
    case = request("POST", "/api/cases", data={"name": case_name}).json()
print(f"Caso: {case['name']} ({case['id']})")

fixtures = {
    "contrato_A_FICTICIO.txt": (
        "CONTRATO FICTÍCIO A\\n"
        "ACME Ltda. e Maria Silva. O pagamento ocorrerá em 30 dias após a emissão "
        "da nota fiscal. Valor: R$ 1.200,00. Data: 12/03/2026.\\n"
        "A entrega deverá ser concluída em até 10 dias úteis após a assinatura."
    ),
    "contrato_B_FICTICIO.txt": (
        "CONTRATO FICTÍCIO B\\n"
        "Beta Serviços Ltda. e Maria Silva. O pagamento ocorrerá em 15 dias após "
        "a aprovação da entrega. Valor: R$ 1.500,00. Data: 13/03/2026.\\n"
        "A entrega deverá ser concluída em até 20 dias corridos após a assinatura."
    ),
    "contrato_C_FICTICIO.txt": (
        "CONTRATO FICTÍCIO C\\n"
        "Gama Tecnologia Ltda. e Maria Silva. O pagamento ocorrerá em 45 dias após "
        "o recebimento da nota fiscal. Valor: R$ 1.800,00. Data: 14/03/2026.\\n"
        "A entrega deverá ser concluída em até 15 dias úteis após a assinatura."
    ),
}
existing = request("GET", f"/api/cases/{case['id']}/documents").json()["documents"]
existing_names = {item["name"] for item in existing}
missing = [(name, content) for name, content in fixtures.items() if name not in existing_names]
if missing:
    files = [("files", (name, content.encode("utf-8"), "text/plain"))
             for name, content in missing]
    result = request("POST", f"/api/cases/{case['id']}/documents",
                     files=files, data={"enable_ocr": "false"}).json()
    print(f"Documentos adicionados: {len(result['documents'])}")
    if result.get("failures"):
        print("Falhas:", result["failures"])
else:
    print("Os três documentos fictícios já estão presentes; nenhum arquivo foi alterado.")

final_docs = request("GET", f"/api/cases/{case['id']}/documents").json()["documents"]
print("Documentos disponíveis:")
for item in final_docs:
    print(f" - {item['name']} ({item['chunks']} trechos)")
