# 보고서 (LaTeX)

고친 뒤 명령 하나로 PDF를 만든다. 결과는 **`report/build/report.pdf`**에 나온다. 명령은 모두 저장소 맨 위 폴더에서 실행한다.

## 처음 한 번: 설치

파이썬 3.9 이상이 필요하다. TeX Live는 필요 없다.

```bash
python3 report/build.py setup
```

[Tectonic](https://tectonic-typesetting.github.io) 0.17.0을 `report/.tools/`에 받는다(macOS, Linux, Windows). 리눅스에서는 한국어 줄바꿈 데이터도 함께 받으므로 `setup`을 꼭 쓴다. 이미 `brew install tectonic`으로 설치했다면 건너뛰어도 된다. 첫 빌드는 LaTeX 패키지(약 50 MB)를 내려받느라 인터넷이 필요하고 3분쯤 걸린다. 그 뒤로는 2초쯤이고 인터넷 없이도 된다. 글꼴은 저장소에 들어 있다.

## 빌드

```bash
python3 report/build.py
```

저장할 때마다 다시 빌드하려면 켜 두고 고친다. 끝낼 때는 Ctrl-C.

```bash
python3 report/build.py watch
```

다음 경우에는 **빌드가 실패하고**(종료 코드 1) 어디가 문제인지 파일과 줄을 알려 준다. 실패하면 `report.pdf`는 마지막으로 성공한 것이 그대로 남는다.

- LaTeX 문법 오류, 없는 그림이나 섹션 파일
- 없는 `\label`이나 문헌을 가리킴, 같은 `\label`이 두 번 있음
- 글꼴에 없는 글자(PDF에서 빈칸이 되는 글자)
- UTF-8이 아닌 파일, 남아 있는 git 충돌 표시

전체 로그는 `report/build/report.log`에 있다.

## 고치기

| 할 일 | 방법 |
|---|---|
| 글 고치기 | `sections/` 안의 파일을 고친다 |
| 제목, 이름, 섹션 순서 | `main.tex` |
| 여백, 글꼴, 줄 간격 | `style.tex` |
| 섹션 더하기 | `sections/새이름.tex`를 만들고 `main.tex`에 `\input{sections/새이름.tex}`를 넣는다 |
| 아직 못 쓴 곳 | `\todo{무엇을 쓸지}`. 빌드할 때 몇 개 남았는지 나온다 |

**그림**: `analysis/figures/`에 있는 그림은 파일 이름만 쓴다. 보고서에만 쓸 그림은 `report/figures/`를 만들어 넣는다.

```latex
\begin{figure}[htbp]
  \centering
  \includegraphics[width=0.9\linewidth]{stairs_signals.png}
  \caption{그림 설명}
  \label{fig:signals}
\end{figure}

그림~\ref{fig:signals}\은 ...
```

`\은`, `\이`, `\을`처럼 쓰면 앞 번호에 맞춰 '은/는', '이/가', '을/를'이 정해진다.

**참고문헌**: `references.bib`에 넣고 본문에서 `~\citep{이름}`으로 쓴다. DOI로 실제 문헌인지 확인하고 넣는다.

**숫자**: 문서마다 쓴 녹화와 판단기 버전이 다르다. 서로 다른 문서의 정확도를 한 표에 섞지 말고, 출처 파일을 주석으로 남긴다.

## GitHub에서 PDF 받기

`report/`나 `analysis/figures/`를 고쳐 푸시하면 [GitHub Actions](../.github/workflows/report.yml)가 같은 명령으로 PDF를 만든다. 실행 결과 화면 아래 Artifacts에서 `report-pdf`를 받는다.

## 빌드 도구를 고쳤다면

```bash
python3 report/test_build.py
```

일부러 망가뜨린 보고서가 정말 실패하는지, 고친 글이 PDF에 나오는지 시험한다. `pdftotext`(poppler)가 있어야 PDF 글자까지 본다. CI에서도 돌린다.

글꼴 [Pretendard](https://github.com/orioncactus/pretendard) 1.3.9는 SIL Open Font License를 따른다([라이선스](fonts/LICENSE-Pretendard.txt)).
