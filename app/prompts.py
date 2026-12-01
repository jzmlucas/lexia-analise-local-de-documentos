"""Prompts e instruções de análise documental adaptáveis ao conteúdo recebido."""
from pathlib import Path
import re

PROMPT_DIR = Path(__file__).resolve().parent.parent / "prompts"
MASTER_PATH = PROMPT_DIR / "PROMPT_MESTRE_ANALISE_JURIDICA.md"
STRATEGY_PATH = PROMPT_DIR / "PROMPTS_ESTRATEGIA.md"
ASSISTANT_PATH = PROMPT_DIR / "PROMPT_ASSISTENTE_JURIDICO.md"


def _block(document: str, heading: str) -> str:
    pattern = rf"(?ms)^## {re.escape(heading)}\s*\n+```text\s*\n(.*?)\n```"
    match = re.search(pattern, document)
    if not match or not match.group(1).strip():
        raise RuntimeError(f"Bloco de prompt ausente: {heading}")
    return match.group(1).strip()


master = MASTER_PATH.read_text(encoding="utf-8")
strategy = STRATEGY_PATH.read_text(encoding="utf-8")
assistant = ASSISTANT_PATH.read_text(encoding="utf-8")
ASSISTANT_SYSTEM = re.search(r"(?s)```text\s*\n(.*?)\n```", assistant)
if not ASSISTANT_SYSTEM or not ASSISTANT_SYSTEM.group(1).strip():
    raise RuntimeError("Prompt do assistente documental ausente")
ASSISTANT_SYSTEM = ASSISTANT_SYSTEM.group(1).strip()
operational = _block(strategy, "Instruções operacionais")
EXTRACTION_SYSTEM = _block(master, "ETAPA 1 — PROMPT DE SISTEMA: EXTRAÇÃO") + "\n\n" + operational
EXTRACTION_USER = _block(master, "ETAPA 1 — PROMPT DE USUÁRIO: EXTRAÇÃO")
SYNTHESIS_SYSTEM = _block(master, "ETAPA 2 — PROMPT DE SISTEMA: SÍNTESE") + "\n\n" + operational
SYNTHESIS_USER = _block(master, "ETAPA 2 — PROMPT DE USUÁRIO: SÍNTESE")

TASK_GUIDANCE = {
    "question": (
        "Responda diretamente à pergunta. Se houver várias interpretações possíveis, "
        "explicite a ambiguidade e apresente somente o que as fontes sustentam."
    ),
    "summary": (
        "Produza um resumo fiel e organizado do material. Preserve objetivo, partes, "
        "datas, valores, obrigações, decisões, ressalvas e conclusões expressas."
    ),
    "analysis": (
        "Faça uma análise documental abrangente, adaptada à natureza real do arquivo. "
        "Identifique estrutura, finalidade, informações relevantes, riscos documentais, "
        "inconsistências e lacunas sem extrapolar as fontes."
    ),
    "comparison": (
        "Compare os documentos, identificando convergências, divergências, versões, "
        "datas, valores, obrigações e informações que não podem ser conciliadas. "
        "Sempre que possível, cite evidências de ambos os documentos."
    ),
    "timeline": (
        "Organize os eventos em ordem cronológica quando as datas forem inequívocas. "
        "Diferencie data do documento, data do fato, envio, recebimento e publicação."
    ),
    "extraction": (
        "Extraia os campos e informações solicitados de forma organizada. Não preencha "
        "campos ausentes por inferência; indique expressamente quando não localizados."
    ),
    "review": (
        "Revise o material procurando inconsistências internas, omissões, divergências, "
        "valores, referências cruzadas e pontos que mereçam conferência humana."
    ),
}


def classify_task(question: str, *, compare: bool = False) -> str:
    q = question.casefold()
    if compare:
        return "comparison"
    if re.search(r"\b(linha do tempo|cronologia|ordem cronol[oó]gica|timeline)\b", q):
        return "timeline"
    if re.search(r"\b(extraia|extrair|liste os campos|identifique os campos|quais s[aã]o os dados)\b", q):
        return "extraction"
    if re.search(r"\b(compare|comparar|diferen[cç]as|semelhan[cç]as|diverg[eê]ncias)\b", q):
        return "comparison"
    if re.search(r"\b(resuma|resumo|sintetize|síntese)\b", q):
        return "summary"
    if re.search(r"\b(revise|revis[aã]o|inconsist[eê]ncias|auditoria|verifique)\b", q):
        return "review"
    if re.search(r"\b(analise|analisar|an[aá]lise|panorama|vis[aã]o geral|todos os documentos|todo o material)\b", q):
        return "analysis"
    return "question"


def task_instruction(task: str) -> str:
    return TASK_GUIDANCE.get(task, TASK_GUIDANCE["question"])


for required, template in {
    "extração": (EXTRACTION_USER, {"filename", "location", "source_id", "content"}),
    "síntese": (SYNTHESIS_USER, {"section_name", "section_purpose", "max_points", "evidence_block"}),
}.items():
    text, fields = template
    missing = {field for field in fields if "{" + field + "}" not in text}
    if missing:
        raise RuntimeError(f"Prompt de {required} sem variáveis obrigatórias: {missing}")

SECTION_INSTRUCTIONS = [
    ("Resumo executivo", "Síntese do objeto, partes, ponto litigioso, momento processual documentado e fatos de maior impacto. Não afirmar andamento atual sem documento."),
    ("Identificação e contexto", "Identificar processo, partes, juízo, natureza da ação, representantes e recorte documental, sem completar dados ausentes."),
    ("Cronologia processual e fática", "Relacionar principais eventos e datas; diferenciar data do fato, protocolo e publicação; alertar inconsistências."),
    ("Alegações, fundamentos e pedidos", "Contrapor narrativa, teses, pedidos e defesas de partes distintas; separar pedido de decisão."),
    ("Provas e elementos documentais", "Identificar peças probatórias, o que elas efetivamente registram, impugnações, pontos controvertidos e limites probatórios."),
    ("Decisões, intimações e prazos mencionados", "Registrar comandos, atos e prazos expressos; jamais calcular vencimento ou afirmar situação atual de prazo."),
    ("Contradições, riscos e questões para revisão", "Comparar versões conflitantes, lacunas relevantes, riscos de interpretação e hipóteses investigativas para o advogado, sem conclusão categórica."),
    ("Providências sugeridas para conferência humana", "Checklist de perguntas e verificações para o advogado: documentos ausentes, status oficial, tempestividade, fontes originais e provas pertinentes."),
]
