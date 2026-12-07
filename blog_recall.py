"""블로그 회상(#274) — 새 글과 같은 주제로 글쓴이가 과거에 쓴 글을 찾아 준다.

시그널 리더는 지금까지 새 글 한 편만 잘라서 읽었다. 오래 읽어 온 독자는 그렇게 읽지 않는다 —
'이 사람이 예전에 이 주제를 어떻게 봤는지'를 떠올리며 읽는다. 여기서 그 기억을 만든다.

- 코퍼스 = 별도 SQLite(환경변수 BLOG_CORPUS_DB, 전체 아카이브) + 라이브 blog_posts(최근 글). 둘 다 없으면 빈 결과.
- 형태소 분석기 없이 동작: 새 글에서 뽑은 낱말(조사 제거)을 과거 글 본문에서 부분 문자열로 찾는다.
- LLM 호출 없음. 실패하면 빈 리스트 — 리더는 새 글만으로 계속한다.
"""
import html
import logging
import math
import os
import re
import sqlite3
from collections import Counter

logger = logging.getLogger("investchat.blog_recall")

_TOKEN = re.compile(r"[A-Za-z가-힣][A-Za-z0-9가-힣&\-]+")      # 한글·영문 혼합어(예: LNG선, AI반도체)도 한 낱말로
_JOSA = ("에서는", "으로는", "에게는", "이라는", "에서도", "으로도", "이라고", "에서", "으로", "에게", "까지", "부터", "처럼", "보다",
         "이나", "라는", "라고", "하고", "이며", "이고", "에는", "에도", "은", "는", "이", "가", "을", "를", "의", "에", "와", "과", "도",
         "만", "로", "나", "며", "고")
_STOP = set("그리고 그러나 하지만 그래서 때문 이번 지난 오늘 내일 어제 우리 여기 저기 이것 그것 저것 이런 그런 저런 있는 없는 있다 없다 "
            "한다 했다 된다 됐다 하는 되는 같은 대한 위한 통해 대해 경우 정도 이후 이전 관련 가장 매우 아주 정말 바로 다시 계속 "
            "많은 많이 조금 모든 어떤 무슨 이제 지금 현재 최근 사실 생각 얘기 이야기 내용 부분 상황 문제 결과 이유 기준 "
            "한줄 코멘트 오늘은 입니다 합니다 있습니다 됩니다 했습니다 있음 없음 되었다 하였다 "
            "THE AND OF TO IN FOR ON IS ARE WAS WITH THAT THIS FROM BY AT AS IT BE AN OR NOT FEAT".split())


def _norm(tok: str) -> str:
    if re.search(r"[가-힣]$", tok):
        for j in _JOSA:                                   # 긴 조사부터 — 어간이 2자 이상 남을 때만 뗀다
            if tok.endswith(j) and len(tok) - len(j) >= 2:
                tok = tok[:-len(j)]
                break
    return tok.upper()


def key_terms(text: str, limit: int = 40) -> Counter:
    """글에서 주제어 후보를 뽑는다(빈도순 상위 limit개)."""
    c = Counter()
    for m in _TOKEN.finditer(html.unescape(text or "")):
        t = _norm(m.group())
        if len(t) >= 2 and t not in _STOP:
            c[t] += 1
    return Counter(dict(c.most_common(limit)))


def load_corpus() -> list:
    """[{log_no,title,post_date,content}] — 아카이브 DB + 라이브 blog_posts 합집합(log_no 중복 제거)."""
    seen, out = set(), []
    paths = []
    arch = os.getenv("BLOG_CORPUS_DB", "")
    if arch and os.path.exists(arch):
        paths.append((arch, "SELECT log_no, title, post_date, content FROM posts WHERE length(content) >= 200"))
    live = os.getenv("DB_PATH", "investchat.db")
    if os.path.exists(live):
        paths.append((live, "SELECT log_no, title, post_date, content FROM blog_posts WHERE length(content) >= 200"))
    for path, sql in paths:
        try:
            con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
            try:
                for log_no, title, post_date, content in con.execute(sql):
                    if log_no not in seen:
                        seen.add(log_no)
                        out.append({"log_no": str(log_no), "title": title or "", "post_date": post_date or "",
                                    "content": content or ""})
            finally:
                con.close()
        except Exception as e:
            logger.debug(f"회상 코퍼스 로드 실패 {path}: {e}")
    return out


def _excerpt(content: str, terms: list, max_chars: int) -> str:
    """주제어가 들어간 문장 위주로 발췌(글 순서 유지). 결론이 끝에 오는 글이 많아 마지막 문장도 붙인다."""
    sents = [s.strip() for s in re.split(r"(?<=[.!?。])\s+|\n+", content or "") if len(s.strip()) >= 12]
    if not sents:
        return (content or "")[:max_chars]
    picked = [i for i, s in enumerate(sents) if any(t in s.upper() for t in terms)]
    keep = sorted(set(picked[:12] + [len(sents) - 1]))
    out, used = [], 0
    for i in keep:
        s = sents[i][:300]
        if used + len(s) > max_chars:
            break
        out.append(s)
        used += len(s) + 1
    return " … ".join(out)


def recall(post: dict, corpus: list = None, k: int = 3, max_chars: int = 900) -> list:
    """새 글(post)과 주제가 겹치는 '더 이전의' 글 k편 → [{'post_date','title','excerpt','score'}]."""
    try:
        corpus = corpus if corpus is not None else load_corpus()
        text = f"{post.get('title', '')} {post.get('title', '')} {post.get('content', '')}"   # 제목 가중
        cand = key_terms(text)
        if not cand or len(corpus) < 5:
            return []
        n = len(corpus)
        haystacks = [(d, f"{d['title']} {d['content']}".upper()) for d in corpus]   # 주제어는 대문자로 정규화돼 있다
        idf = {}
        for t in cand:
            df = sum(1 for _, h in haystacks if t in h)
            if 2 <= df <= max(3, n * 0.25):               # 너무 드문 낱말(오타)·너무 흔한 낱말은 주제어가 아니다
                idf[t] = math.log(n / df)
        top = sorted(idf, key=lambda t: cand[t] * idf[t], reverse=True)[:12]
        if len(top) < 3:
            return []
        me, my_date = str(post.get("log_no", "")), post.get("post_date") or "9999"
        scored = []
        for d, h in haystacks:
            if d["log_no"] == me or (d["post_date"] or "") >= my_date:
                continue                                  # 과거 글만(미래 정보 차단)
            hit = [t for t in top if t in h]
            if len(hit) < 3:
                continue
            score = sum(idf[t] for t in hit) + sum(idf[t] for t in hit if t in d["title"].upper())
            scored.append((score, d, hit))
        scored.sort(key=lambda x: x[0], reverse=True)
        if scored:                                        # 1등에 한참 못 미치는 결과는 같은 주제가 아니다
            scored = [x for x in scored if x[0] >= scored[0][0] * 0.55]
        return [{"post_date": d["post_date"], "title": d["title"], "score": round(s, 1),
                 "excerpt": _excerpt(d["content"], hit, max_chars)} for s, d, hit in scored[:k]]
    except Exception as e:
        logger.warning(f"블로그 회상 실패: {e}")
        return []


def recall_block(post: dict, corpus: list = None, k: int = 3) -> str:
    """프롬프트에 붙일 회상 블록. 없으면 ''."""
    rel = recall(post, corpus, k=k)
    if not rel:
        return ""
    lines = ["[글쓴이가 과거에 같은 주제로 쓴 글 — 관점의 연속·변화를 읽는 데만 쓸 것. 당시 시황을 지금처럼 말하지 말 것]"]
    for r in rel:
        lines.append(f"· ({r['post_date']}) {r['title']}: {r['excerpt']}")
    return "\n".join(lines)
