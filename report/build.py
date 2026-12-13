#!/usr/bin/env python3
"""보고서 PDF를 만든다. 파이썬 기본 라이브러리만 쓴다.

    python3 report/build.py          한 번 빌드
    python3 report/build.py watch    저장할 때마다 다시 빌드 (Ctrl-C로 끝냄)
    python3 report/build.py setup    정해 둔 버전의 tectonic을 report/.tools/에 받기

Tectonic은 참조가 없거나 글자가 빠져도 성공으로 끝나므로, 로그를 읽어 그런 경우도 실패로 처리한다.
실패하면 0이 아닌 값으로 끝나고 build/report.pdf는 바꾸지 않는다.
"""
import hashlib
import io
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
BUILD = HERE / "build"
PDF = BUILD / "report.pdf"
SUBMIT = HERE / "main.pdf"  # 팀이 커밋해 공유하는 PDF. 빌드가 성공할 때마다 같은 내용으로 덮어쓴다.
LOG = BUILD / "report.log"
TOOLS = HERE / ".tools"
FIGURES = HERE.parent / "analysis" / "figures"

TECTONIC = "0.17.0"
# LaTeX 패키지 묶음. 주소를 고정해 어느 컴퓨터에서나 같은 패키지를 쓴다.
BUNDLE = "https://relay.fullyjustified.net/default_bundle_v33.tar"
RELEASE = "https://github.com/tectonic-typesetting/tectonic/releases/download/tectonic%40{v}/tectonic-{v}-{target}"
DOWNLOADS = {  # (운영체제, CPU): (파일, SHA-256)
    ("Darwin", "arm64"): ("aarch64-apple-darwin.tar.gz", "a3f1cac7c5678f01661a92212f58480ae3b0634115d880dbc59e2953ded45667"),
    ("Darwin", "x86_64"): ("x86_64-apple-darwin.tar.gz", "7c90ef5b6ddb1eb1937e4337add5237b79338e4b9676459fa91187d24d6cdf80"),
    ("Linux", "x86_64"): ("x86_64-unknown-linux-musl.tar.gz", "8533d07f9ccbd7a65824b9e0459041bca34af1eb33daba48f59215593753a3b7"),
    ("Linux", "aarch64"): ("aarch64-unknown-linux-musl.tar.gz", "b10954a95404f3ab2328d2fa59a5ebab8e657f893fab096f98be8db7c0c979b8"),
    ("Windows", "AMD64"): ("x86_64-pc-windows-msvc.zip", "f61ce51f0b0ade1015b7de7ef368541c5424e9756ecbd0d7af97d6d48030845f"),
}
# 리눅스용 정적 tectonic에는 한국어 줄바꿈 데이터가 빠져 있어 따로 받아 옆에 둔다.
# 버전은 tectonic에 들어 있는 ICU(71)와 같아야 한다.
ICU_DATA = "icudt71l.dat"
ICU_URL = "https://github.com/unicode-org/icu/releases/download/release-71-1/icu4c-71_1-data-bin-l.zip"
ICU_SHA256 = "a55588cb4064202b2d840e66c6147d48940795e30d9da11c1a5fc068b8b9a993"
BINARY = "tectonic.exe" if os.name == "nt" else "tectonic"
WATCHED = {".tex", ".bib", ".bst", ".sty", ".cls", ".png", ".jpg", ".jpeg", ".pdf", ".otf", ".ttf"}


def say(text=""):
    print(text, flush=True)


def show(path):
    """지금 폴더 아래에 있으면 짧게, 아니면 전체 경로로 적는다."""
    relative = os.path.relpath(path)
    return str(path) if relative.startswith("..") else relative


# --- tectonic 준비 ---------------------------------------------------------

def download(url, sha256):
    say(f"받는 중: {url}")
    with urllib.request.urlopen(url, timeout=120) as response:
        data = response.read()
    if hashlib.sha256(data).hexdigest() != sha256:
        sys.exit("받은 파일이 예상과 달라요(SHA-256 불일치). 설치하지 않았어요.")
    return io.BytesIO(data)


def install(name, data):
    TOOLS.mkdir(exist_ok=True)
    partial = TOOLS / (name + ".part")
    partial.write_bytes(data)
    partial.chmod(0o755)
    partial.replace(TOOLS / name)


def setup():
    key = (platform.system(), platform.machine())
    if key not in DOWNLOADS:
        sys.exit(f"이 컴퓨터({key[0]} {key[1]})용 파일이 없어요. tectonic {TECTONIC}을 직접 설치해 주세요.")
    if key[0] == "Linux":
        install(ICU_DATA, zipfile.ZipFile(download(ICU_URL, ICU_SHA256)).read(ICU_DATA))
    target, sha256 = DOWNLOADS[key]
    archive = download(RELEASE.format(v=TECTONIC, target=target), sha256)
    if target.endswith(".zip"):
        install(BINARY, zipfile.ZipFile(archive).read(BINARY))
    else:
        install(BINARY, tarfile.open(fileobj=archive).extractfile(BINARY).read())
    say(f"설치했어요: {show(TOOLS / BINARY)}")


def find_tectonic():
    local = TOOLS / BINARY
    path = os.environ.get("TECTONIC") or (str(local) if local.exists() else shutil.which("tectonic"))
    if not path:
        sys.exit("tectonic이 없어요. 먼저 실행해 주세요: python3 report/build.py setup")
    version = subprocess.run([path, "--version"], capture_output=True, text=True).stdout.split()
    if TECTONIC not in version:
        say(f"주의: tectonic {TECTONIC}이 아니라 {' '.join(version)}을 쓰고 있어요. "
            "결과가 다르면 python3 report/build.py setup 을 실행해 주세요.")
    return path


# --- 검사 -----------------------------------------------------------------

def sources():
    return sorted([*HERE.glob("*.tex"), *HERE.glob("sections/**/*.tex"), *HERE.glob("*.bib")])


def check_sources():
    """컴파일해도 오류 없이 이상한 글자로 찍히는 것들을 미리 찾는다."""
    problems = []
    for path in sources():
        name = path.relative_to(HERE)
        try:
            text = path.read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            problems.append(f"{name}: UTF-8이 아니에요. 편집기에서 UTF-8로 다시 저장해 주세요.")
            continue
        for number, line in enumerate(text.splitlines(), 1):
            if re.match(r"(<{7}|>{7})( |$)|={7}$", line):
                problems.append(f"{name}:{number}: git 충돌 표시가 남아 있어요.")
            if "�" in line:
                problems.append(f"{name}:{number}: 깨진 글자(U+FFFD)가 있어요.")
    return problems


def locate(needle):
    """문제가 된 이름이나 글자가 있는 곳을 찾아 ' ← 파일:줄'로 돌려준다."""
    found = []
    for path in sources():
        for number, line in enumerate(path.read_text("utf-8").splitlines(), 1):
            if needle in re.sub(r"(?<!\\)%.*", "", line):
                found.append(f"{path.relative_to(HERE)}:{number}")
    return "  ← " + ", ".join(found[:3]) if found else ""


def unwrap(log):
    """TeX가 79칸에서 자른 줄을 다시 잇는다. 칸 수는 UTF-16 단위로 센다."""
    lines, joined = [], False
    for line in log.splitlines():
        if joined:
            lines[-1] += line
        else:
            lines.append(line)
        joined = len(line.encode("utf-16-le")) // 2 == 79
    return "\n".join(lines)


def check_log(log, blg):
    """(실패로 볼 문제, 알려만 줄 것)을 돌려준다."""
    errors, notes = [], []
    log = unwrap(log)

    for key in re.findall(r"Reference `(.+?)' on page", log):
        errors.append(f"없는 \\label을 가리켜요: {key}{locate('{' + key + '}')}")
    for key in re.findall(r"Citation `(.+?)' on page", log):
        errors.append(f"references.bib에 없는 문헌이에요: {key}{locate(key)}")
    for key in re.findall(r"Label `(.+?)' multiply defined", log):
        errors.append(f"같은 \\label이 두 번 있어요: {key}{locate('label{' + key + '}')}")
    for name in re.findall(r"File `(.+?)' not found", log):
        errors.append(f"파일이 없어요: {name}{locate(name)}")

    missing = re.findall(r"Missing character: There is no (.*?)(?: \(U\+([0-9A-F]+)\))? in font ([^\n!]*)", log)
    for char, code, font in missing:
        char = chr(int(code, 16)) if code else char
        code = " ".join(f"U+{ord(c):04X}" for c in char)
        font = font.split("/OT")[0].strip("[]")
        errors.append(f"글꼴에 없는 글자라 빈칸으로 나와요: '{char}' ({code}, 글꼴 {font}){locate(char)}")
    if len(missing) < log.count("Missing character:"):
        errors.append("글꼴에 없는 글자가 있어요. build/report.log에서 'Missing character'를 찾아보세요.")

    # 위에서 놓친 것이 있어도 LaTeX의 마지막 요약으로 잡는다.
    if not errors and re.search(r"There were (undefined|multiply-defined)", log):
        errors.append("정의되지 않은 참조나 인용이 있어요. build/report.log에서 'Warning'을 찾아보세요.")
    if "Label(s) may have changed" in log:
        errors.append("여러 번 돌려도 참조 번호가 정해지지 않았어요.")

    if re.search(r"There (was|were) \d+ error message", blg) or "I couldn't open" in blg:
        detail = "\n".join("    " + line for line in blg.splitlines()[2:12])
        errors.append("references.bib을 읽다가 오류가 났어요.\n" + detail)
    notes += [f"참고문헌: {line[9:]}" for line in blg.splitlines() if line.startswith("Warning--")]

    for width, where in re.findall(r"Overfull \\hbox \(([\d.]+)pt too wide\) (.*)", log):
        if float(width) > 3:
            notes.append(f"글이나 표가 오른쪽으로 {float(width):.0f}pt 넘쳤어요 ({where})")
    return list(dict.fromkeys(errors)), list(dict.fromkeys(notes))


def check_unused():
    main = re.sub(r"(?<!\\)%.*", "", (HERE / "main.tex").read_text("utf-8"))
    return [f"sections/{path.name}은 main.tex에 없어서 PDF에 안 나와요."
            for path in sorted(HERE.glob("sections/*.tex"))
            if not re.search(r"\{sections/" + re.escape(path.stem) + r"(\.tex)?\}", main)]


def latex_error(output, log):
    """컴파일이 멈췄을 때 사람이 볼 부분만 고른다."""
    if "failed to create linebreak iterator" in output:
        return ("이 tectonic에는 한국어 줄바꿈 데이터가 없어요. "
                "python3 report/build.py setup 을 실행한 뒤 다시 빌드해 주세요.")
    head = [line[7:] for line in output.splitlines() if line.startswith("error: ")
            and "something bad happened" not in line and "unrecoverable" not in line]
    at = re.search(r"^! .*?(?=\n\n|\nNo pages|\nOutput written|\Z)", unwrap(log), re.M | re.S)
    context = at.group(0).splitlines()[:12] if at else []
    if not head and not context:  # 네트워크 오류처럼 TeX 밖에서 난 문제
        context = output.strip().splitlines()[-12:]
    missing = re.findall(r"(?:picture or PDF file|File) [`'](.+?)'", "\n".join(head))
    where = "".join(locate(Path(name).stem) for name in missing[:1])
    return "\n".join(["LaTeX 오류" + where, *("    " + line for line in head + context)])


# --- 빌드 -----------------------------------------------------------------

def run_tectonic(command):
    env = dict(os.environ)
    beside = Path(command[0]).parent
    if (beside / ICU_DATA).exists():
        env["ICU_DATA"] = str(beside)
    process = subprocess.Popen(command, cwd=HERE, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    lines, downloading = [], False
    for line in process.stdout:
        lines.append(line.decode("utf-8", "replace"))
        if not downloading and "downloading" in lines[-1]:
            downloading = True
            say("처음 쓰는 LaTeX 패키지를 받고 있어요. 첫 빌드는 몇 분 걸릴 수 있어요.")
    return process.wait(), "".join(lines)


def build():
    started = time.time()
    tectonic = find_tectonic()
    BUILD.mkdir(exist_ok=True)
    errors, notes, log = check_sources(), [], ""

    # 매번 빈 폴더에서 시작해 이전 빌드의 찌꺼기가 결과를 바꾸지 않게 한다.
    with tempfile.TemporaryDirectory(dir=BUILD, prefix="tmp-") as work:
        if not errors:
            code, output = run_tectonic(
                [tectonic, "-X", "compile", "--bundle", BUNDLE, "--keep-logs", "--outdir", work, "main.tex"])

            def read(suffix):
                path = Path(work, "main" + suffix)
                return path.read_text("utf-8", "replace") if path.exists() else ""

            log = read(".log")
            LOG.write_text(log or output, "utf-8")
            pdf = Path(work, "main.pdf")
            if code != 0:
                errors.append(latex_error(output, log))
            elif not pdf.exists() or not log:
                errors.append("PDF나 로그가 만들어지지 않았어요.\n" + output[-1500:])
            else:
                errors, notes = check_log(log, read(".blg"))
                if not errors:
                    os.replace(pdf, PDF)
                    shutil.copyfile(PDF, SUBMIT)

    if errors:
        say(f"\n빌드 실패: 문제 {len(errors)}개")
        for error in errors:
            say(f"  - {error}")
        say(f"{show(PDF)}는 마지막으로 성공한 빌드 그대로예요." if PDF.exists() else "PDF를 만들지 않았어요.")
        return False

    for note in notes + check_unused():
        say(f"  참고: {note}")
    pages = re.search(r"Output written on .*?\((\d+) pages?", unwrap(log))
    say(f"빌드 성공: {show(PDF)} "
        f"({pages.group(1) + '쪽, ' if pages else ''}남은 TODO {log.count('REPORT-TODO')}개, {time.time() - started:.1f}초)")
    return True


def snapshot():
    state = {}
    for root in (HERE, FIGURES):
        for path in root.rglob("*"):
            if path.suffix.lower() in WATCHED and BUILD not in path.parents and TOOLS not in path.parents:
                try:
                    stat = path.stat()
                except OSError:  # 편집기가 저장하면서 잠깐 지운 파일
                    continue
                state[path] = (stat.st_mtime_ns, stat.st_size)
    return state


def watch():
    say("저장하면 다시 빌드해요. 끝내려면 Ctrl-C.")
    built = None
    while True:
        now = snapshot()
        if now == built:
            time.sleep(0.5)
            continue
        time.sleep(0.3)  # 여러 파일이 한꺼번에 저장되는 중이면 기다린다
        if snapshot() != now:
            continue
        if built is not None:
            changed = sorted({p for p, _ in now.items() ^ built.items()})
            say(f"\n[{time.strftime('%H:%M:%S')}] 바뀜: " + ", ".join(os.path.relpath(p, HERE) for p in changed[:5]))
        built = now  # 빌드하는 동안 저장한 것은 다음 차례에 잡힌다
        build()


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    command = sys.argv[1] if len(sys.argv) == 2 else "build" if len(sys.argv) == 1 else ""
    if command == "setup":
        setup()
    elif command == "watch":
        try:
            watch()
        except KeyboardInterrupt:
            say("\n끝냈어요.")
    elif command == "build":
        sys.exit(0 if build() else 1)
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
