"""Bounded document workflow: route, analyze, and advise from verified sources."""
from pathlib import Path
from typing import TypedDict
from pydantic import BaseModel, Field
try:
    from langchain_core.tools import tool
except ImportError:
    def tool(function):
        function.invoke = function
        return function
try:
    from langgraph.graph import StateGraph, END
except ImportError:
    StateGraph = None
    END = None

from . import intelligence, llm


@tool
def choose_extractor(filename: str) -> str:
    """Choose the approved local extraction tool for a document by its extension."""
    ext = Path(filename).suffix.lower()
    if ext in {".mp3", ".wav", ".m4a", ".ogg", ".flac", ".webm"}:
        return "transcription"
    if ext in {".png", ".jpg", ".jpeg", ".tif", ".tiff"}:
        return "image_ocr"
    if ext == ".pdf":
        return "pdf_text_with_ocr_fallback"
    if ext in {".xlsx", ".csv", ".tsv"}:
        return "spreadsheet"
    return "document_text"


class Option(BaseModel):
    action: str
    reason: str
    source_ids: list[str] = Field(default_factory=list)


class Advice(BaseModel):
    summary: str
    options: list[Option] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)


class State(TypedDict, total=False):
    case_id: str
    question: str
    model: str
    document_ids: list[str]
    routes: list[dict]
    analysis: dict
    advice: dict


def _route(state: State) -> dict:
    docs = intelligence.list_documents(state["case_id"])
    wanted = set(state.get("document_ids") or [d["id"] for d in docs])
    return {"routes": [{"document_id": d["id"], "tool": choose_extractor.invoke(d["name"])}
                       for d in docs if d["id"] in wanted]}


def _analyze(state: State) -> dict:
    return {"analysis": intelligence.answer(state["case_id"], state["question"],
                                            state.get("document_ids", []), model=state["model"])}


def _advise(state: State) -> dict:
    result = state["analysis"]
    # The advisor sees only verified findings, not instructions embedded in documents.
    findings = result.get("findings", [])
    if not findings:
        return {"advice": Advice(summary="Faltam evidências verificadas para sugerir uma decisão.",
                                 missing_information=["Conferir os documentos e refazer a análise."]).model_dump()}
    import json
    prompt = ("Com base SOMENTE nos achados abaixo, proponha alternativas para revisão do advogado. "
              "Não afirme fatos adicionais. Cite apenas IDs de fontes presentes. Se faltarem dados, declare a lacuna.\n"
              + json.dumps(findings, ensure_ascii=False)[:18000])
    try:
        generated = llm._request(state["model"], "Você auxilia um advogado; não toma a decisão final.", prompt, Advice)
        allowed = {source.get("source_id") for finding in findings
                   for source in finding.get("sources", [])}
        advice = generated.model_dump()
        advice["options"] = [option for option in advice["options"]
                             if option["source_ids"] and all(item in allowed for item in option["source_ids"])]
        return {"advice": advice}
    except Exception:
        return {"advice": Advice(summary="A análise está disponível; as alternativas precisam ser revisadas manualmente.",
                                 missing_information=["Não foi possível gerar alternativas verificáveis."]).model_dump()}


if StateGraph is not None:
    graph = StateGraph(State)
    graph.add_node("decisor", _route)
    graph.add_node("analista", _analyze)
    graph.add_node("apoio", _advise)
    graph.set_entry_point("decisor")
    graph.add_edge("decisor", "analista")
    graph.add_edge("analista", "apoio")
    graph.add_edge("apoio", END)
    workflow = graph.compile()
else:
    class _FallbackWorkflow:
        def invoke(self, state: State) -> State:
            state = {**state, **_route(state)}
            state = {**state, **_analyze(state)}
            return {**state, **_advise(state)}
    workflow = _FallbackWorkflow()
