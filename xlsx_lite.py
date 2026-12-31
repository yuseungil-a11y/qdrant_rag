"""
4.11.0: 질문 파일용 아주 작은 .xlsx 읽기·쓰기(표준 라이브러리만). 첫 시트의 1·2열 글자만 읽는다.

- 받은 파일은 믿지 않는다: 압축을 풀 때 부품마다·전체 크기와 항목 수를 제한하고(zip 폭탄), 필요한 XML 부품만 메모리로 읽는다
  (디스크에 풀지 않음). XML은 expat으로 흘려 읽으며 DTD·엔티티 선언이 있으면 바로 거절한다(엔티티 폭탄·외부 엔티티).
- 수식은 계산하지 않고 엑셀이 저장해 둔 마지막 값만 쓴다. 외부 링크·매크로·그림 등 다른 부품은 열지 않는다.
- 예외는 고정 문구뿐이다(셀 내용·파일 이름 없음).
"""
from __future__ import annotations

import io
import re
import zipfile
import zlib
from pyexpat import ExpatError, ParserCreate
from xml.sax.saxutils import escape

MAX_ENTRIES = 1000
MAX_PART_BYTES = 8 * 1024 * 1024
MAX_TOTAL_BYTES = 20 * 1024 * 1024
MAX_STRINGS = 200_000
MAX_ELEMENTS = 500_000  # XML 부품 하나의 요소 수
MAX_DEPTH = 64
MAX_CELL_CHARS = 32_767  # 엑셀 셀 하나의 상한
COLUMNS = 2


class XlsxError(Exception):
    """고정 문구만 담는다."""


class _Stop(Exception):
    pass


def _bad() -> XlsxError:
    return XlsxError("엑셀(.xlsx) 파일을 읽지 못했습니다(암호가 걸렸거나 손상된 파일).")


class _Package:
    def __init__(self, raw: bytes):
        self._zip = zipfile.ZipFile(io.BytesIO(raw))
        infos = self._zip.infolist()
        if len(infos) > MAX_ENTRIES:
            raise XlsxError("엑셀 파일 안의 항목이 너무 많습니다.")
        self._infos = {}
        for info in infos:
            if info.filename in self._infos:
                raise _bad()  # 같은 이름이 두 번 - 정상 파일이 아님
            self._infos[info.filename] = info
        self._left = MAX_TOTAL_BYTES

    def read(self, name: str, required: bool = True) -> bytes | None:
        info = self._infos.get(name)
        if info is None:
            if required:
                raise _bad()
            return None
        if info.flag_bits & 0x1 or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise _bad()
        limit = min(MAX_PART_BYTES, self._left)
        too_big = XlsxError("엑셀 파일을 풀면 너무 큽니다.")
        if info.file_size > limit:
            raise too_big
        with self._zip.open(info) as f:  # 적힌 크기를 믿지 않고 실제로 푼 양도 제한한다
            data = f.read(limit + 1)
        if len(data) > limit:
            raise too_big
        self._left -= len(data)
        return data


def _parse(data: bytes, start, end=None, text=None):
    """start(name, attrs)/end(name)/text(chars) - 이름은 네임스페이스를 뗀 것."""
    parser = ParserCreate(namespace_separator=" ")
    parser.buffer_text = True

    def refuse(*_args):
        raise XlsxError("허용하지 않는 XML 선언(DTD)이 들어 있는 파일입니다.")

    parser.StartDoctypeDeclHandler = refuse
    parser.EntityDeclHandler = refuse
    parser.ExternalEntityRefHandler = refuse
    count = depth = 0

    def on_start(name, attrs):
        nonlocal count, depth
        count += 1
        depth += 1
        if count > MAX_ELEMENTS or depth > MAX_DEPTH:
            raise XlsxError("엑셀 파일의 구조가 너무 복잡합니다.")
        start(name.rsplit(" ", 1)[-1], attrs)

    def on_end(name):
        nonlocal depth
        depth -= 1
        if end is not None:
            end(name.rsplit(" ", 1)[-1])

    parser.StartElementHandler = on_start
    parser.EndElementHandler = on_end
    if text is not None:
        parser.CharacterDataHandler = text
    try:
        parser.Parse(data, True)
    except _Stop:
        pass




def _first_sheet_name(package: _Package) -> str:
    found = []

    def on_sheet(name, attrs):
        if name == "sheet":
            found.append(next((v for k, v in attrs.items() if k.endswith(" id")), ""))
            raise _Stop

    _parse(package.read("xl/workbook.xml"), on_sheet)
    if not found or not found[0]:
        raise _bad()
    target = []

    def on_rel(name, attrs):
        if name == "Relationship" and attrs.get("Id") == found[0]:
            if attrs.get("TargetMode") == "External" or not attrs.get("Type", "").endswith("/worksheet"):
                raise XlsxError("첫 시트가 표가 아닙니다. 첫 시트에 질문과 정답 문서를 적어 주세요.")
            target.append(attrs.get("Target", ""))
            raise _Stop

    _parse(package.read("xl/_rels/workbook.xml.rels"), on_rel)
    if not target:
        raise _bad()
    path = target[0]
    parts = [] if path.startswith("/") else ["xl"]
    for part in path.split("/"):
        if part == "..":
            if not parts:
                raise _bad()
            parts.pop()
        elif part not in ("", "."):
            parts.append(part)
    return "/".join(parts)


def _unescape(text: str) -> str:
    """엑셀이 제어문자를 적는 방식(_x000D_ 등)."""
    return re.sub(r"_x([0-9A-Fa-f]{4})_", lambda m: chr(int(m.group(1), 16)), text)


class _TextRun:
    """<t> 글자를 모은다(후리가나 rPh 안은 제외). 셀 하나의 글자 수를 제한한다."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.parts, self.size, self.on, self.phonetic = [], 0, False, 0

    def start(self, name):
        if name == "rPh":
            self.phonetic += 1
        elif name == "t" and not self.phonetic:
            self.on = True

    def end(self, name):
        if name == "rPh":
            self.phonetic -= 1
        elif name == "t":
            self.on = False

    def add(self, chars):
        self.size += len(chars)
        if self.size > MAX_CELL_CHARS:
            raise XlsxError("셀 하나의 글자가 너무 많습니다.")
        self.parts.append(chars)

    def text(self, chars):
        if self.on:
            self.add(chars)

    def value(self) -> str:
        return _unescape("".join(self.parts))


def _shared_strings(package: _Package) -> list[str]:
    data = package.read("xl/sharedStrings.xml", required=False)
    strings: list[str] = []
    if data is None:
        return strings
    run = _TextRun()

    def start(name, _attrs):
        if name == "si":
            run.reset()
        run.start(name)

    def end(name):
        run.end(name)
        if name == "si":
            if len(strings) >= MAX_STRINGS:
                raise XlsxError("엑셀 파일의 글자 항목이 너무 많습니다.")
            strings.append(run.value())

    _parse(data, start, end, run.text)
    return strings


def _number_text(raw: str) -> str:
    """숫자 셀: 12345.0·1.2345E4 -> 12345. 정수가 아니면 적힌 그대로."""
    raw = raw.strip()
    if re.fullmatch(r"-?\d{1,15}", raw):
        return raw
    try:
        value = float(raw)
    except ValueError:
        return raw
    return str(int(value)) if abs(value) < 1e15 and value == int(value) else raw


def _column(ref: str) -> int | None:
    m = re.match(r"([A-Z]{1,3})\d", ref)
    if m is None:
        return None
    n = 0
    for c in m.group(1):
        n = n * 26 + ord(c) - 64
    return n - 1


def read_rows(raw: bytes, max_rows: int) -> list[tuple[int, str, str]]:
    """첫 시트에서 내용이 있는 행의 (엑셀 행 번호, 1열, 2열 글자). max_rows행을 모으면 멈춘다."""
    try:
        package = _Package(raw)
        sheet = package.read(_first_sheet_name(package))
        strings = _shared_strings(package)
        rows: list[tuple[int, str, str]] = []
        cells = [""] * COLUMNS
        state = {"row": 0, "col": -1, "type": "", "in_value": False}
        run, value = _TextRun(), _TextRun()

        def start(name, attrs):
            if name == "row":
                cells[:] = [""] * COLUMNS
                state["col"] = -1
                number = attrs.get("r", "")
                state["row"] = int(number) if re.fullmatch(r"[0-9]{1,7}", number) else state["row"] + 1
            elif name == "c":
                col = _column(attrs.get("r", ""))
                state["col"] = state["col"] + 1 if col is None else col
                state["type"] = attrs.get("t", "n")
                run.reset()
                value.reset()
            elif name == "v":
                state["in_value"] = True
            run.start(name)

        def text(chars):
            if state["in_value"]:
                value.add(chars)
            else:
                run.text(chars)

        def end(name):
            run.end(name)
            if name == "v":
                state["in_value"] = False
            elif name == "c" and 0 <= state["col"] < COLUMNS:
                kind, body = state["type"], "".join(value.parts)
                if kind == "s":
                    body = body.strip()
                    if not re.fullmatch(r"\d{1,9}", body) or int(body) >= len(strings):
                        raise _bad()
                    cells[state["col"]] = strings[int(body)]
                elif kind == "inlineStr":
                    cells[state["col"]] = run.value()
                elif kind == "str":
                    cells[state["col"]] = _unescape(body)
                elif kind == "e":  # #N/A 등
                    cells[state["col"]] = ""
                elif kind == "b":
                    cells[state["col"]] = {"1": "TRUE", "0": "FALSE"}.get(body.strip(), "")
                else:
                    cells[state["col"]] = _number_text(body)
            elif name == "row" and any(cell.strip() for cell in cells):
                rows.append((state["row"], cells[0], cells[1]))
                if len(rows) >= max_rows:
                    raise _Stop
            elif name == "sheetData":
                raise _Stop

        _parse(sheet, start, end, text)
        return rows
    except (zipfile.BadZipFile, zlib.error, ExpatError, EOFError, ValueError, LookupError, OverflowError,
            NotImplementedError, RuntimeError, OSError):
        raise _bad() from None


_NS = "http://schemas.openxmlformats.org/"
_XML = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'


def build(rows) -> bytes:
    """글자만 든 시트 하나짜리 .xlsx(예시 파일용)."""
    body = "".join(
        f'<row r="{r}">' + "".join(
            f'<c r="{chr(65 + c)}{r}" t="inlineStr"><is><t xml:space="preserve">{escape(str(cell))}</t></is></c>'
            for c, cell in enumerate(row)) + "</row>"
        for r, row in enumerate(rows, 1))
    main, rel = _NS + "spreadsheetml/2006/main", _NS + "officeDocument/2006/relationships"
    content = "application/vnd.openxmlformats-officedocument.spreadsheetml."
    parts = {
        "[Content_Types].xml":
            f'<Types xmlns="{_NS}package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            f'<Override PartName="/xl/workbook.xml" ContentType="{content}sheet.main+xml"/>'
            f'<Override PartName="/xl/worksheets/sheet1.xml" ContentType="{content}worksheet+xml"/></Types>',
        "_rels/.rels":
            f'<Relationships xmlns="{_NS}package/2006/relationships">'
            f'<Relationship Id="rId1" Type="{rel}/officeDocument" Target="xl/workbook.xml"/></Relationships>',
        "xl/workbook.xml":
            f'<workbook xmlns="{main}" xmlns:r="{rel}"><sheets><sheet name="질문" sheetId="1" r:id="rId1"/></sheets></workbook>',
        "xl/_rels/workbook.xml.rels":
            f'<Relationships xmlns="{_NS}package/2006/relationships">'
            f'<Relationship Id="rId1" Type="{rel}/worksheet" Target="worksheets/sheet1.xml"/></Relationships>',
        "xl/worksheets/sheet1.xml":
            f'<worksheet xmlns="{main}"><cols><col min="1" max="1" width="50" customWidth="1"/>'
            f'<col min="2" max="2" width="30" customWidth="1"/></cols><sheetData>{body}</sheetData></worksheet>',
    }
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in parts.items():
            z.writestr(name, _XML + text)
    return out.getvalue()
