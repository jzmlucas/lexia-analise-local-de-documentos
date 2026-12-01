"""Ingestão multimodal/textual com localização de origem para o RAG."""
from dataclasses import dataclass, field
from email import policy
from email.parser import BytesParser
from html.parser import HTMLParser
import csv
import hashlib
import html
import io
import json
import re
from pathlib import Path
from functools import lru_cache
import xml.etree.ElementTree as ET
import zipfile

try:
    import pymupdf as fitz
except ImportError:  # compatibilidade com versões antigas de PyMuPDF
    import fitz

from docx import Document

SUPPORTED_EXTENSIONS = {
    ".pdf", ".docx", ".pptx", ".txt", ".md", ".log", ".yaml", ".yml",
    ".toml", ".ini", ".sql", ".csv", ".tsv", ".xlsx", ".json", ".xml",
    ".html", ".htm", ".eml", ".rtf",
    ".png", ".jpg", ".jpeg", ".tif", ".tiff",
    ".mp3", ".wav", ".m4a", ".ogg", ".flac", ".webm",
}
MAX_FILE_BYTES = 30 * 1024 * 1024
MAX_TOTAL_BYTES = 120 * 1024 * 1024
MAX_FILES = 100
CHUNK_CHARS = 6500
CHUNK_OVERLAP = 350


@dataclass
class Chunk:
    id: str
    doc_id: str
    filename: str
    location: str
    text: str


@dataclass
class IngestedDoc:
    id: str
    filename: str
    sha256: str
    total_pages: int
    unreadable_pages: list[int] = field(default_factory=list)
    ocr_pages: list[int] = field(default_factory=list)
    sparse_pages: list[int] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    chunks: list[Chunk] = field(default_factory=list)


class _VisibleHTML(HTMLParser):
    """Extract visible HTML text without scripts, styles or embedded instructions from code."""
    BLOCK_TAGS = {
        "p", "div", "br", "li", "tr", "td", "th", "section", "article",
        "h1", "h2", "h3", "h4", "h5", "h6", "header", "footer", "blockquote",
    }

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.hidden_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style", "noscript", "template"}:
            self.hidden_depth += 1
        elif not self.hidden_depth and tag in self.BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in {"script", "style", "noscript", "template"} and self.hidden_depth:
            self.hidden_depth -= 1
        elif not self.hidden_depth and tag in self.BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.hidden_depth and data.strip():
            self.parts.append(data.strip())

    def text(self) -> str:
        return re.sub(r"[ \t]+", " ", "\n".join(self.parts)).strip()


def _html_to_text(value: str) -> str:
    parser = _VisibleHTML()
    parser.feed(value)
    parser.close()
    return parser.text()


def _rtf_to_text(data: bytes) -> str:
    """Conservative RTF text extraction; formatting is discarded, content is retained."""
    text = data.decode("cp1252", errors="replace")
    text = re.sub(
        r"\\'([0-9a-fA-F]{2})",
        lambda match: bytes.fromhex(match.group(1)).decode("cp1252", errors="replace"),
        text,
    )
    text = re.sub(
        r"\\u(-?\d+)\??",
        lambda match: chr(int(match.group(1)) if int(match.group(1)) >= 0
                          else int(match.group(1)) + 65536),
        text,
    )
    text = re.sub(r"\\(par|line|row|page)\b ?", "\n", text, flags=re.I)
    text = re.sub(r"\\tab\b ?", "\t", text, flags=re.I)
    text = re.sub(r"\\\\[~_-]", " ", text)
    text = re.sub(r"\\[a-zA-Z]+-?\d* ?", "", text)
    text = re.sub(r"\\\\[^a-zA-Z]", "", text)
    text = text.replace("{", "").replace("}", "")
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _chunks_from_text(doc: IngestedDoc, text: str, position: str, marker: str) -> None:
    text = text.replace("\x00", " ").strip()
    if not text:
        return
    step = CHUNK_CHARS - CHUNK_OVERLAP
    starts = list(range(0, len(text), step))
    for index, start in enumerate(starts, 1):
        chunk = text[start : start + CHUNK_CHARS].strip()
        if not chunk or (len(chunk) < CHUNK_OVERLAP and index > 1):
            continue
        doc.chunks.append(Chunk(
            id=f"{doc.id}-{marker}-T{index:02d}",
            doc_id=doc.id,
            filename=doc.filename,
            location=f"{position} · trecho {index}",
            text=chunk,
        ))


def _ocr_page(page) -> str | None:
    try:
        import pytesseract
        from PIL import Image

        image = page.get_pixmap(matrix=fitz.Matrix(1.8, 1.8), alpha=False)
        pil = Image.frombytes("RGB", [image.width, image.height], image.samples)
        return pytesseract.image_to_string(pil, lang="por+eng", config="--psm 3")
    except Exception:
        return None


def _docx_blocks(data: bytes) -> str:
    from docx.oxml.ns import qn
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    document = Document(io.BytesIO(data))
    blocks = []
    for child in document.element.body.iterchildren():
        if child.tag == qn("w:p"):
            paragraph = Paragraph(child, document)
            if paragraph.text.strip():
                blocks.append(paragraph.text)
        elif child.tag == qn("w:tbl"):
            table = Table(child, document)
            for row in table.rows:
                blocks.append(" | ".join(cell.text.strip().replace("\n", " / ") for cell in row.cells))
    for index, section in enumerate(document.sections, 1):
        header = "\n".join(p.text for p in section.header.paragraphs if p.text.strip())
        footer = "\n".join(p.text for p in section.footer.paragraphs if p.text.strip())
        if header:
            blocks.append(f"[Cabeçalho da seção {index}]\n{header}")
        if footer:
            blocks.append(f"[Rodapé da seção {index}]\n{footer}")
    return "\n".join(blocks)


def _pptx_blocks(data: bytes, doc: IngestedDoc) -> str:
    """Read visible text from PPTX slide XML without a heavyweight office runtime."""
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise ValueError("Arquivo PPTX inválido") from exc

    def slide_number(path: str) -> int:
        match = re.search(r"slide(\d+)\.xml$", path)
        return int(match.group(1)) if match else 0

    with archive:
        slide_names = sorted(
            (name for name in archive.namelist()
             if re.fullmatch(r"ppt/slides/slide\d+\.xml", name)),
            key=slide_number,
        )
        doc.total_pages = len(slide_names)
        blocks = []
        for name in slide_names:
            number = slide_number(name)
            try:
                slide_root = ET.fromstring(archive.read(name))
            except ET.ParseError:
                doc.sparse_pages.append(number)
                continue
            paragraphs = []
            for element in slide_root.iter():
                if element.tag.endswith("}p"):
                    value = "".join(
                        child.text or "" for child in element.iter()
                        if child.tag.endswith("}t")
                    ).strip()
                    if value:
                        paragraphs.append(value)
            if paragraphs:
                blocks.append(f"SLIDE {number}\n" + "\n".join(paragraphs))
            else:
                doc.sparse_pages.append(number)
    if doc.sparse_pages:
        doc.warnings.append(
            "Slides sem texto extraível: " + ", ".join(map(str, doc.sparse_pages[:60])) +
            ". Elementos gráficos podem exigir OCR ou conferência visual."
        )
    return "\n\n".join(blocks)


def _image_text(data: bytes) -> str:
    try:
        from PIL import Image
        import pytesseract
        return pytesseract.image_to_string(Image.open(io.BytesIO(data)), lang="por+eng")
    except Exception:
        return ""


@lru_cache(maxsize=2)
def _whisper_model(name: str):
    from faster_whisper import WhisperModel
    return WhisperModel(name, device="cpu", compute_type="int8")


def _transcribe_audio(data: bytes, ext: str) -> tuple[str, float]:
    """Transcribe locally and preserve segment timestamps for source citations."""
    import os
    import tempfile

    with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as source:
        source.write(data)
        path = source.name
    try:
        model = _whisper_model(os.getenv("LEXIA_WHISPER_MODEL", "small"))
        segments, info = model.transcribe(path, language="pt", vad_filter=True)
        if info.duration > 7200:
            raise ValueError("Áudio maior que duas horas")
        lines = [f"[{part.start:.1f}s–{part.end:.1f}s] {part.text.strip()}" for part in segments if part.text.strip()]
        return "\n".join(lines), info.duration
    finally:
        os.unlink(path)


def _email_to_text(data: bytes) -> str:
    message = BytesParser(policy=policy.default).parsebytes(data)
    headers = []
    for key in ("Subject", "From", "To", "Cc", "Date", "Message-ID"):
        value = message.get(key)
        if value:
            headers.append(f"{key}: {value}")
    bodies, attachments = [], []
    if message.is_multipart():
        parts = message.walk()
    else:
        parts = [message]
    html_body = ""
    for part in parts:
        if part.is_multipart():
            continue
        filename = part.get_filename()
        if filename:
            attachments.append(filename)
            continue
        content_type = part.get_content_type()
        if content_type not in {"text/plain", "text/html"}:
            continue
        try:
            payload = part.get_content()
        except Exception:
            raw = part.get_payload(decode=True) or b""
            payload = raw.decode(part.get_content_charset() or "utf-8", errors="replace")
        if content_type == "text/plain" and str(payload).strip():
            bodies.append(str(payload).strip())
        elif content_type == "text/html":
            html_body += str(payload)
    if not bodies and html_body:
        bodies.append(_html_to_text(html_body))
    if attachments:
        headers.append("Anexos mencionados: " + ", ".join(attachments))
    return "\n".join(headers) + "\n\n" + "\n\n".join(bodies)


def _table_text(data: str, delimiter: str | None = None) -> str:
    sample = data[:4096]
    if delimiter is None:
        try:
            delimiter = csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
        except csv.Error:
            delimiter = ","
    rows = csv.reader(io.StringIO(data), delimiter=delimiter)
    return "\n".join(
        f"linha {index}: " + " | ".join(value for value in row)
        for index, row in enumerate(rows, 1)
    )


def ingest_file(doc_id: str, name: str, data: bytes, enable_ocr: bool = False) -> IngestedDoc:
    filename = Path(name.replace("\\", "/")).name
    ext = Path(filename).suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise ValueError(
            f"Formato não suportado: {filename}. Formatos aceitos: PDF, DOCX, PPTX, XLSX, "
            "CSV/TSV, TXT/MD, HTML, JSON, XML, EML, RTF e imagens com OCR."
        )
    if not data:
        raise ValueError(f"Arquivo vazio: {filename}")
    if len(data) > MAX_FILE_BYTES:
        raise ValueError(f"Arquivo maior que 30 MB: {filename}")
    doc = IngestedDoc(
        id=doc_id, filename=filename, sha256=hashlib.sha256(data).hexdigest(), total_pages=1,
    )

    if ext in {".mp3", ".wav", ".m4a", ".ogg", ".flac", ".webm"}:
        try:
            transcript, duration = _transcribe_audio(data, ext)
        except ImportError as exc:
            raise ValueError("Transcrição local indisponível; instale faster-whisper") from exc
        doc.total_pages = max(1, int(duration // 60) + 1)
        _chunks_from_text(doc, transcript, "áudio (tempo indicado na transcrição)", "AUDIO")
        if not doc.chunks:
            doc.warnings.append("Nenhuma fala foi identificada no áudio.")
    elif ext == ".pdf":
        try:
            pdf = fitz.open(stream=data, filetype="pdf")
        except Exception as exc:
            raise ValueError(f"PDF inválido ou protegido: {filename}") from exc
        with pdf:
            if pdf.needs_pass:
                raise ValueError(f"PDF protegido por senha: {filename}")
            doc.total_pages = len(pdf)
            for page_index, page in enumerate(pdf, 1):
                text = page.get_text(sort=True)
                if len(re.sub(r"\s+", "", text)) < 40 and enable_ocr:
                    ocr_text = _ocr_page(page)
                    if ocr_text and len(re.sub(r"\s+", "", ocr_text)) >= 40:
                        text = ocr_text
                        doc.ocr_pages.append(page_index)
                if not text.strip():
                    doc.unreadable_pages.append(page_index)
                    continue
                if len(re.sub(r"\s+", "", text)) < 40:
                    doc.sparse_pages.append(page_index)
                _chunks_from_text(doc, text, f"página {page_index}", f"P{page_index:04d}")
        if doc.sparse_pages:
            doc.warnings.append(
                "Texto escasso nas páginas " + ", ".join(map(str, doc.sparse_pages[:60])) +
                "; verificar extração/OCR."
            )
        if doc.unreadable_pages:
            doc.warnings.append(
                f"{len(doc.unreadable_pages)} página(s) sem texto legível: " +
                ", ".join(map(str, doc.unreadable_pages[:60])) +
                (". Ative OCR local ou forneça PDF pesquisável." if not enable_ocr
                 else ". OCR indisponível ou insuficiente nessas páginas.")
            )

    elif ext == ".docx":
        try:
            text = _docx_blocks(data)
        except Exception as exc:
            raise ValueError(f"DOCX inválido: {filename}") from exc
        _chunks_from_text(doc, text, "trecho textual (sem página verificável)", "DOC")
        doc.warnings.append("DOCX: referências indicam trechos; paginação pode variar entre editores.")

    elif ext == ".pptx":
        try:
            text = _pptx_blocks(data, doc)
        except Exception as exc:
            raise ValueError(f"PPTX inválido: {filename}") from exc
        for slide_number, slide_text in re.findall(r"(?ms)^SLIDE (\d+)\n(.*?)(?=^SLIDE \d+\n|\Z)", text):
            _chunks_from_text(doc, slide_text, f"slide {slide_number}", f"S{int(slide_number):04d}")
        if not text.strip():
            doc.warnings.append("A apresentação não contém texto extraível; elementos gráficos exigem OCR/conferência.")

    elif ext == ".xlsx":
        try:
            from openpyxl import load_workbook
            book = load_workbook(io.BytesIO(data), read_only=True, data_only=False)
            doc.total_pages = len(book.sheetnames)
            for sheet in book:
                rows = (
                    f"linha {row_index}: " + " | ".join(
                        str(value) if value is not None else "" for value in row
                    )
                    for row_index, row in enumerate(sheet.iter_rows(values_only=True), 1)
                )
                _chunks_from_text(doc, "\n".join([f"PLANILHA: {sheet.title}", *rows]),
                                  f"planilha {sheet.title}", f"XLS-{len(doc.chunks)+1:04d}")
            book.close()
        except Exception as exc:
            raise ValueError(f"XLSX inválido: {filename}") from exc

    elif ext in {".png", ".jpg", ".jpeg", ".tif", ".tiff"}:
        if not enable_ocr:
            doc.warnings.append("Imagem requer OCR ativado para leitura textual.")
        else:
            _chunks_from_text(doc, _image_text(data), "imagem (OCR; conferir original)", "IMG")
            if not doc.chunks:
                doc.warnings.append("OCR de imagem indisponível ou sem texto legível.")

    else:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = data.decode("cp1252", errors="replace")

        if ext in {".csv", ".tsv"}:
            text = _table_text(text, "\t" if ext == ".tsv" else None)
            location = "tabela (linhas identificadas)"
        elif ext in {".html", ".htm"}:
            text = _html_to_text(text)
            location = "conteúdo HTML (sem paginação)"
        elif ext == ".json":
            try:
                text = json.dumps(json.loads(text), ensure_ascii=False, indent=2)
            except json.JSONDecodeError as exc:
                raise ValueError(f"JSON inválido: {filename}") from exc
            location = "estrutura JSON (sem paginação)"
        elif ext == ".xml":
            try:
                element = ET.fromstring(text)
                try:
                    ET.indent(element, space="  ")
                except AttributeError:
                    pass
                text = ET.tostring(element, encoding="unicode")
            except ET.ParseError as exc:
                raise ValueError(f"XML inválido: {filename}") from exc
            location = "estrutura XML (sem paginação)"
        elif ext == ".eml":
            text = _email_to_text(data)
            location = "e-mail (cabeçalhos e corpo)"
        elif ext == ".rtf":
            text = _rtf_to_text(data)
            location = "documento RTF (sem paginação)"
        else:
            location = "trecho textual (sem paginação)"

        marker = ext.lstrip(".").upper()[:8] or "TXT"
        _chunks_from_text(doc, text, location, marker)
        if ext in {".txt", ".md", ".log", ".yaml", ".yml", ".toml", ".ini", ".sql"}:
            doc.warnings.append("Arquivo textual sem paginação: referências indicam trechos identificados.")

    if not doc.chunks:
        doc.warnings.append("Nenhum trecho legível foi extraído deste documento.")
    return doc
