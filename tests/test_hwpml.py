"""HWPML(XML 형식) .hwp 읽기."""
import pathlib
import tempfile
import unittest

import register

DOC = ('<?xml version="1.0" encoding="utf-8"?><HWPML Version="2.1"><HEAD/><BODY><SECTION>'
       '<P><TEXT><CHAR>제목<TAB/>첫째</CHAR></TEXT></P>'
       '<P><TEXT><TABLE><CELL><P><TEXT><CHAR>표 안 글자</CHAR></TEXT></P></CELL></TABLE>'
       '<CHAR>표 뒤 글자</CHAR></TEXT></P></SECTION></BODY><TAIL/></HWPML>')


class HwpmlTest(unittest.TestCase):
    def _file(self, data: bytes) -> pathlib.Path:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = pathlib.Path(folder.name) / "a.hwp"
        path.write_bytes(data)
        return path

    def test_reads_body_and_table_text_once(self):
        text = register.read_hwp(self._file(b"\xef\xbb\xbf" + DOC.encode("utf-8")))
        self.assertEqual(text, "제목\t첫째\n\n표 안 글자표 뒤 글자")

    def test_other_xml_is_a_read_failure(self):
        with self.assertRaises(ValueError):
            register.read_hwp(self._file(b'<?xml version="1.0"?><other/>'))


if __name__ == "__main__":
    unittest.main()
