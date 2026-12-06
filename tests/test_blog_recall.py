"""#274 — 블로그 회상: 새 글과 같은 주제의 과거 글을 찾아 리더 프롬프트에 붙인다."""
import sqlite3

import aifund
import blog_recall as br


def _corpus():
    filler = "오늘은 날씨가 좋아서 산책을 다녀왔고 저녁에는 국수를 먹었다. "
    docs = [
        {"log_no": "1", "title": "조선업 수주 사이클과 후판 가격", "post_date": "2024-03-01",
         "content": "조선업 수주가 늘고 있다. 후판 가격이 오르면 조선사 마진이 줄어든다. LNG선 발주가 핵심이다. " + filler * 5},
        {"log_no": "2", "title": "LNG선 발주가 몰리는 이유", "post_date": "2025-01-10",
         "content": "카타르 LNG선 발주가 조선업 수주잔고를 채운다. 도크가 부족해 선가가 오른다. 후판 가격 협상이 변수다. " + filler * 5},
        {"log_no": "3", "title": "주말에 뭐먹지 국수 이야기", "post_date": "2025-02-01", "content": filler * 20},
        {"log_no": "4", "title": "금리와 환율 이야기", "post_date": "2025-03-01",
         "content": "기준금리가 내려가면 환율이 움직인다. 국채 금리와 달러 인덱스를 본다. " + filler * 5},
        {"log_no": "5", "title": "반도체 장비 수출 규제", "post_date": "2025-04-01",
         "content": "노광 장비 수출 규제가 강화됐다. 반도체 장비 업체의 중국 매출이 줄어든다. " + filler * 5},
        {"log_no": "6", "title": "조선업 미래 글(나중 글)", "post_date": "2026-12-31",
         "content": "조선업 수주와 LNG선 발주, 후판 가격을 다시 본다. 도크 부족이 이어진다. " + filler * 5},
    ]
    return docs


def test_key_terms_strip_particles_and_stopwords():
    t = br.key_terms("조선업이 살아나고 있다. 조선업의 수주가 늘었고 그리고 LNG선을 본다. &quot;후판&quot;")
    assert t["조선업"] == 2 and "수주" in t and "LNG선" in t and "후판" in t
    assert "그리고" not in t and "QUOT" not in t


def test_recall_finds_same_topic_past_posts_only():
    new = {"log_no": "9", "title": "조선업 수주 호황은 언제까지", "post_date": "2026-06-01",
           "content": "조선업 수주가 다시 늘었다. LNG선 발주와 후판 가격, 도크 부족을 점검한다. 조선업 수주잔고가 3년치다."}
    rel = br.recall(new, _corpus(), k=3)
    titles = [r["title"] for r in rel]
    assert titles and set(titles) <= {"조선업 수주 사이클과 후판 가격", "LNG선 발주가 몰리는 이유"}   # 같은 주제만
    assert "조선업 미래 글(나중 글)" not in titles                    # 새 글보다 나중 글은 못 본다(미래 정보 차단)
    assert all(r["excerpt"] for r in rel)


def test_recall_returns_nothing_for_unrelated_or_tiny_corpus():
    new = {"log_no": "9", "title": "양자컴퓨터 큐비트", "post_date": "2026-06-01", "content": "큐비트 오류 정정과 초전도 방식"}
    assert br.recall(new, _corpus()) == []
    assert br.recall(new, _corpus()[:2]) == []
    assert br.recall_block(new, _corpus()) == ""


def test_load_corpus_merges_archive_and_live_without_duplicates(tmp_path, monkeypatch):
    arch, live = tmp_path / "arch.db", tmp_path / "live.db"
    con = sqlite3.connect(arch)
    con.execute("CREATE TABLE posts (log_no TEXT, title TEXT, post_date TEXT, content TEXT)")
    con.executemany("INSERT INTO posts VALUES (?,?,?,?)", [("1", "옛 글", "2023-01-01", "가" * 300), ("2", "겹치는 글", "2026-05-01", "나" * 300)])
    con.commit(); con.close()
    con = sqlite3.connect(live)
    con.execute("CREATE TABLE blog_posts (log_no TEXT, title TEXT, post_date TEXT, content TEXT)")
    con.executemany("INSERT INTO blog_posts VALUES (?,?,?,?)", [("2", "겹치는 글", "2026-05-01", "나" * 300), ("3", "새 글", "2026-12-01", "다" * 300)])
    con.commit(); con.close()
    monkeypatch.setenv("BLOG_CORPUS_DB", str(arch))
    monkeypatch.setenv("DB_PATH", str(live))
    assert sorted(d["log_no"] for d in br.load_corpus()) == ["1", "2", "3"]
    monkeypatch.setenv("BLOG_CORPUS_DB", str(tmp_path / "missing.db"))          # 아카이브가 없어도 라이브만으로 동작
    assert sorted(d["log_no"] for d in br.load_corpus()) == ["2", "3"]


def _reader_setup(tmp_path, monkeypatch, recall_on):
    import agents
    import db
    monkeypatch.setenv("DB_PATH", str(tmp_path / "t.db"))
    db.init_db()
    for k, v in (("NEW_DESK_ENABLED", True), ("BLOG_SIGNAL_ENABLED", True), ("BLOG_RECALL_ENABLED", recall_on),
                 ("_blog_buys_date", None), ("_blog_buys_count", 0)):
        monkeypatch.setattr(aifund, k, v)
    seen = {}
    monkeypatch.setattr(agents, "_call_claude_cli",
                        lambda sysp, prompt, **k: seen.update(prompt=prompt, sysp=sysp, kw=k) or "[]")
    today = aifund._today_kst()
    db.save_blog_post("b", "100", "조선업 수주 호황은 언제까지", today,
                      "조선업 수주가 다시 늘었다. LNG선 발주와 후판 가격, 도크 부족을 점검한다. " + "머리말 " * 700 + "한줄 코멘트: 도크가 병목이다.")
    return seen


def test_reader_prompt_unchanged_when_recall_off(tmp_path, monkeypatch):
    seen = _reader_setup(tmp_path, monkeypatch, recall_on=False)
    monkeypatch.setattr(br, "load_corpus", lambda: (_ for _ in ()).throw(AssertionError("꺼져 있으면 코퍼스를 읽지 않는다")))
    aifund.run_blog_stock_review(batch=1)
    assert "과거에 같은 주제로 쓴 글" not in seen["prompt"]
    assert "…(중략)…" in seen["prompt"]                                # 기존처럼 잘라 읽는다


def test_reader_gets_fuller_text_and_recall_when_on(tmp_path, monkeypatch):
    seen = _reader_setup(tmp_path, monkeypatch, recall_on=True)
    monkeypatch.setattr(br, "load_corpus", _corpus)
    aifund.run_blog_stock_review(batch=1)
    assert "과거에 같은 주제로 쓴 글" in seen["prompt"] and "LNG선 발주가 몰리는 이유" in seen["prompt"]
    assert "…(중략)…" not in seen["prompt"]                            # 이 길이면 전문을 그대로 읽힌다
    assert seen["kw"]["timeout"] == 300


def test_reader_survives_recall_failure(tmp_path, monkeypatch):
    seen = _reader_setup(tmp_path, monkeypatch, recall_on=True)

    def boom():
        raise RuntimeError("corpus locked")
    monkeypatch.setattr(br, "load_corpus", boom)
    r = aifund.run_blog_stock_review(batch=1)
    assert r["posts"] == 1 and "조선업 수주 호황" in seen["prompt"]      # 회상이 죽어도 새 글은 읽는다
