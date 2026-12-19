#!/usr/bin/env python3
"""빌드가 맞게 성공하고 맞게 실패하는지 확인한다.

    python3 report/test_build.py

보고서를 임시 폴더에 복사해 일부러 고치고 망가뜨리므로 원본은 바뀌지 않는다.
pdftotext(poppler)가 있으면 고친 글이 PDF에 실제로 들어갔는지도 본다.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SECTION = "sections/conclusion.tex"

sys.path.insert(0, str(HERE))
import build as builder  # noqa: E402


class BuildTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.report = root / "report"
        shutil.copytree(HERE, self.report, ignore=shutil.ignore_patterns("build", ".tools", "__pycache__"))
        shutil.copytree(builder.FIGURES, root / "analysis" / "figures")
        self.env = {**os.environ, "TECTONIC": builder.find_tectonic(), "PYTHONIOENCODING": "utf-8"}
        self.pdf = self.report / "build" / "report.pdf"

    def add(self, text, name=SECTION):
        with open(self.report / name, "a", encoding="utf-8") as file:
            file.write("\n" + text + "\n")

    def build(self):
        run = subprocess.run([sys.executable, str(self.report / "build.py")], env=self.env,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8")
        return run.returncode, run.stdout

    def succeeds(self):
        code, output = self.build()
        self.assertEqual(code, 0, output)
        self.assertTrue(self.pdf.exists())
        return output

    def fails(self, *expected):
        code, output = self.build()
        self.assertEqual(code, 1, output)
        self.assertFalse(self.pdf.exists(), "실패했는데 PDF가 생겼다")
        for text in expected:
            self.assertIn(text, output)

    def pdf_text(self):
        if not shutil.which("pdftotext"):
            if os.environ.get("CI"):
                self.fail("CI에 pdftotext가 없다")
            self.skipTest("pdftotext가 없어 PDF 글자는 확인하지 않았다")
        text = subprocess.run(["pdftotext", str(self.pdf), "-"], stdout=subprocess.PIPE, check=True)
        return "".join(text.stdout.decode("utf-8").split())

    # 고치면 PDF에 나온다

    def test_edit_shows_up_in_pdf(self):
        self.add(r"훑어보니 값이 뚜렷했다~\citep{testkey}. 그림~\ref{fig:test} 참고." "\n"
                 r"\begin{figure}[htbp]\centering\includegraphics[width=5cm]{stairs_example.png}"
                 r"\caption{시험용 그림}\label{fig:test}\end{figure}")
        self.add("@misc{testkey, author={홍길동}, title={시험용 문헌}, year={2026}}", "references.bib")
        self.succeeds()
        text = self.pdf_text()
        caption = re.search(r"Figure(\d+)\.시험용그림", text)
        self.assertIsNotNone(caption)
        for expected in (f"훑어보니값이뚜렷했다(홍길동,2026).그림{caption[1]}참고.",
                         "홍길동.시험용문헌",
                         "IndoorWalkingActivityandFloorRecognition",
                         "ConvergentIoTProjectDesign.", "Preprint."):
            self.assertIn(expected, text)
        for unexpected in ("AUTHORERR", "Correspondenceto:", "Preprint.2026"):
            self.assertNotIn(unexpected, text)

    def test_decomposed_hangul_is_composed(self):
        self.add(unicodedata.normalize("NFD", "맥에서 복사한 글"))
        self.succeeds()
        self.assertIn("맥에서복사한글", self.pdf_text())

    def test_hangul_in_math_and_code(self):
        self.add(r"$x_{수직} = 가속도$, \texttt{한글 코드}, \textbf{漢字}")
        self.succeeds()
        text = self.pdf_text()
        for expected in ("수직", "가속도", "한글코드", "漢字"):
            self.assertIn(expected, text)

    def test_unused_section_is_reported(self):
        (self.report / "sections/extra.tex").write_text("내용", "utf-8")
        self.assertIn("sections/extra.tex", self.succeeds())

    # 망가지면 실패한다

    def test_undefined_reference(self):
        self.add(r"그림~\ref{fig:없는그림}")
        self.fails("fig:없는그림", SECTION)

    def test_undefined_citation(self):
        self.add(r"\citep{nosuchpaper}")
        self.fails("nosuchpaper", SECTION)

    def test_duplicate_label(self):
        self.add(r"\section{또}\label{sec:intro}")
        self.fails("sec:intro")

    def test_missing_figure(self):
        self.add(r"\includegraphics{nosuchfigure.png}")
        self.fails("nosuchfigure.png", SECTION)

    def test_missing_section_file(self):
        self.add(r"\input{sections/nosuchsection}")
        self.fails("nosuchsection")

    def test_missing_glyph(self):
        self.add("눈사람 ☃")
        self.fails("U+2603", SECTION)

    def test_missing_glyph_in_math(self):
        self.add("$x_{\u2603}$")
        self.fails("U+2603", SECTION)

    def test_syntax_error(self):
        self.add(r"\undefinedcommand")
        self.fails("Undefined control sequence", SECTION)

    def test_unclosed_brace(self):
        self.add(r"\textbf{안 닫음")
        self.fails("LaTeX 오류")

    def test_broken_bibliography(self):
        self.add("@article{broken, title={닫지 않음", "references.bib")
        self.fails("references.bib")

    def test_wrong_encoding(self):
        with open(self.report / SECTION, "ab") as file:
            file.write("한글".encode("cp949"))
        self.fails("UTF-8", SECTION)

    def test_conflict_marker(self):
        self.add("<<<<<<< HEAD\n나\n=======\n너\n>>>>>>> main")
        self.fails("충돌", SECTION)

    def test_failure_keeps_last_pdf(self):
        self.succeeds()
        before = self.pdf.read_bytes()
        self.add(r"\undefinedcommand")
        self.assertEqual(self.build()[0], 1)
        self.assertEqual(self.pdf.read_bytes(), before)

    # 저장하면 다시 빌드한다

    def test_watch_rebuilds_after_save_and_after_error(self):
        log = open(Path(self.tmp.name) / "watch.txt", "w+", encoding="utf-8")
        self.addCleanup(log.close)
        process = subprocess.Popen([sys.executable, str(self.report / "build.py"), "watch"],
                                   env=self.env, stdout=log, stderr=subprocess.STDOUT)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)

        def wait_for(word, count):
            deadline = time.time() + 120
            while time.time() < deadline and process.poll() is None:
                log.seek(0)
                if log.read().count(word) >= count:
                    return
                time.sleep(0.2)
            log.seek(0)
            self.fail(f"'{word}' {count}번을 기다리다 끝났다:\n{log.read()}")

        wait_for("빌드 성공", 1)
        original = (self.report / SECTION).read_text("utf-8")
        self.add(r"\undefinedcommand")
        wait_for("빌드 실패", 1)
        (self.report / SECTION).write_text(original + "\n감시하다가 고친 글\n", "utf-8")
        wait_for("빌드 성공", 2)
        self.assertIn("감시하다가고친글", self.pdf_text())


if __name__ == "__main__":
    unittest.main(verbosity=2)
