import io
import zipfile
import pytest
from services.interview.src.parsers.factory import DocumentParserFactory
from services.interview.src.parsers.docx_parser import DOCXDocumentParser

def create_sample_docx(xml_body: str) -> bytes:
    xml_content = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:body>
    {xml_body}
  </w:body>
</w:document>"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("word/document.xml", xml_content)
    return buf.getvalue()

def test_document_parser_factory_docx():
    parser = DocumentParserFactory.get_parser("candidate_resume.docx")
    assert isinstance(parser, DOCXDocumentParser)

def test_docx_parser_extracts_paragraphs_and_tables():
    body = """
    <w:p><w:r><w:t>Alice Smith</w:t></w:r></w:p>
    <w:p><w:r><w:t>Software Engineer</w:t></w:r></w:p>
    <w:tbl>
      <w:tr>
        <w:tc><w:p><w:r><w:t>Python</w:t></w:r></w:p></w:tc>
        <w:tc><w:p><w:r><w:t>FastAPI</w:t></w:r></w:p></w:tc>
      </w:tr>
    </w:tbl>
    <w:p><w:r><w:t>Experience:</w:t><w:br/><w:t>5 years building cloud applications.</w:t></w:r></w:p>
    """
    docx_bytes = create_sample_docx(body)
    parser = DOCXDocumentParser()
    parsed_text = parser.parse(docx_bytes, "resume.docx")

    assert "Alice Smith" in parsed_text
    assert "Software Engineer" in parsed_text
    assert "Python | FastAPI" in parsed_text
    assert "5 years building cloud applications." in parsed_text

def test_docx_parser_corrupted_file():
    parser = DOCXDocumentParser()
    with pytest.raises(ValueError, match="Invalid docx file"):
        parser.parse(b"not a valid zip file", "bad.docx")

def test_docx_parser_empty_file():
    parser = DOCXDocumentParser()
    assert parser.parse(b"", "empty.docx") == ""
