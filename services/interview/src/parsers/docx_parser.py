import io
import zipfile
import xml.etree.ElementTree as ET
from services.interview.src.core.interfaces.document_parser import IDocumentParser

class DOCXDocumentParser(IDocumentParser):
    """Parses Word .docx document files without external third-party dependencies."""

    XML_NAMESPACES = {
        "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    }

    def _extract_paragraph_text(self, p_elem: ET.Element) -> str:
        texts = []
        for node in p_elem.iter():
            tag = node.tag.split("}")[-1] if "}" in node.tag else node.tag
            if tag == "t" and node.text:
                texts.append(node.text)
            elif tag == "tab":
                texts.append("\t")
            elif tag in ("br", "cr"):
                texts.append("\n")
        return "".join(texts).strip()

    def _extract_element(self, elem: ET.Element) -> list[str]:
        w_ns = self.XML_NAMESPACES["w"]
        tag = elem.tag.split("}")[-1] if "}" in elem.tag else elem.tag
        if tag == "p":
            text = self._extract_paragraph_text(elem)
            return [text] if text else []
        elif tag == "tbl":
            rows = []
            for tr in elem.findall(f"{{{w_ns}}}tr"):
                row_cells = []
                for tc in tr.findall(f"{{{w_ns}}}tc"):
                    cell_p_texts = [
                        self._extract_paragraph_text(p)
                        for p in tc.iter(f"{{{w_ns}}}p")
                    ]
                    cell_text = " ".join(t for t in cell_p_texts if t)
                    if cell_text:
                        row_cells.append(cell_text)
                if row_cells:
                    rows.append(" | ".join(row_cells))
            return rows
        elif tag in ("sdt", "sdtContent", "customXml"):
            results = []
            for child in elem:
                results.extend(self._extract_element(child))
            return results
        return []

    def parse(self, file_bytes: bytes, file_name: str) -> str:
        if not file_bytes:
            return ""

        try:
            with zipfile.ZipFile(io.BytesIO(file_bytes)) as zf:
                if "word/document.xml" not in zf.namelist():
                    raise ValueError("Invalid docx: missing word/document.xml")
                info = zf.getinfo("word/document.xml")
                if info.file_size > 20 * 1024 * 1024:
                    raise ValueError("Invalid docx: uncompressed document.xml exceeds 20 MB limit")
                xml_content = zf.read("word/document.xml")

            root = ET.fromstring(xml_content)
            w_ns = self.XML_NAMESPACES["w"]
            body = root.find(f"{{{w_ns}}}body")

            lines = []
            if body is not None:
                for child in body:
                    lines.extend(self._extract_element(child))
            else:
                for p in root.iter(f"{{{w_ns}}}p"):
                    text = self._extract_paragraph_text(p)
                    if text:
                        lines.append(text)

            return "\n\n".join(lines).strip()
        except zipfile.BadZipFile:
            raise ValueError(f"Invalid docx file '{file_name}': corrupted or not a valid docx archive.")
        except Exception as e:
            if isinstance(e, ValueError):
                raise
            raise ValueError(f"Failed to parse docx document '{file_name}': {e}")
