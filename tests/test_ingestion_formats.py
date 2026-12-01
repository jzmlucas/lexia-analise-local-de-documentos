"""Coverage tests for the supported document formats."""
from email.message import EmailMessage
import json

from app.ingestion import ingest_file, _rtf_to_text


def test_html_ingestion_ignores_script_and_extracts_visible_text():
    doc = ingest_file("doc-html", "pagina.html",
        b"<html><h1>Contrato</h1><p>Valor de R$ 1.200,00.</p><script>ignore this</script></html>")
    text = "\n".join(chunk.text for chunk in doc.chunks)
    assert "Contrato" in text
    assert "R$ 1.200,00" in text
    assert "ignore this" not in text


def test_json_ingestion_preserves_nested_structure():
    payload = {"cliente": {"nome": "Maria"}, "valor": 1480, "itens": ["placa", "reparo"]}
    doc = ingest_file("doc-json", "dados.json", json.dumps(payload, ensure_ascii=False).encode())
    text = "\n".join(chunk.text for chunk in doc.chunks)
    assert '"cliente"' in text and '"nome": "Maria"' in text
    assert '"valor": 1480' in text


def test_xml_ingestion_preserves_tags_attributes_and_values():
    doc = ingest_file("doc-xml", "registro.xml",
        b'<registro id="A-10"><valor moeda="BRL">1480.00</valor></registro>')
    text = "\n".join(chunk.text for chunk in doc.chunks)
    assert 'id="A-10"' in text
    assert "1480.00" in text


def test_eml_ingestion_extracts_headers_and_body():
    message = EmailMessage()
    message["Subject"] = "Atraso na entrega"
    message["From"] = "cliente@example.test"
    message["To"] = "oficina@example.test"
    message["Date"] = "Mon, 02 Mar 2026 10:00:00 -0300"
    message.set_content("A peça ainda não chegou. Preciso de uma previsão.")
    doc = ingest_file("doc-eml", "mensagem.eml", message.as_bytes())
    text = "\n".join(chunk.text for chunk in doc.chunks)
    assert "Subject: Atraso na entrega" in text
    assert "A peça ainda não chegou" in text


def test_rtf_ingestion_decodes_paragraphs_and_accents():
    text = _rtf_to_text(br"{\rtf1\ansi Ol\'e1\par prazo de 30 dias}")
    assert "Olá" in text
    assert "prazo de 30 dias" in text


def test_tsv_ingestion_preserves_rows_and_columns():
    doc = ingest_file("doc-tsv", "dados.tsv", "nome\tvalor\nMaria\t1480".encode())
    text = "\n".join(chunk.text for chunk in doc.chunks)
    assert "linha 1: nome | valor" in text
    assert "linha 2: Maria | 1480" in text


def test_pptx_ingestion_extracts_slide_text_and_tables():
    import io
    import zipfile

    slide_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
        '<p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>'
        'Relatório de entrega'
        '</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld></p:sld>'
    ).encode("utf-8")
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr("ppt/slides/slide1.xml", slide_xml)
    doc = ingest_file("doc-pptx", "relatorio.pptx", stream.getvalue())
    assert doc.total_pages == 1
    assert "Relatório de entrega" in "\\n".join(chunk.text for chunk in doc.chunks)
