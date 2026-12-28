"""Synthetic questions only. Visibility and factual status are independent."""
import pytest

from core import shadow


@pytest.fixture(scope="module")
def sample(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("speech")
    src = tmp / "source"
    (src / "dreams").mkdir(parents=True)
    (src / "dreams/SYNTHESIS.md").write_text(
        "## 索引以外的材料\n"
        "### 禾苗额度\n建议增加三成。\n"
        "### 山村支教\n摘录：我教过一年的书。\n"
        "### 旧班次\n历史版本里班车定在周四。\n"
        "### 新班次\n已经决定班车改到周五。\n"
        "### 云台搬场\n尚未确认，可能要下周。\n"
        "### 草本养护\n罗勒三天浇一次水。\n"
        "### 纸盒软件\n又叫松箱，用于装订。\n"
        "### 预算建议书\n核算结果为八元。\n"
        "### 放映约定\n放映在傍晚开始。\n"
        "### 海报设计\n放映海报由纸张印刷。\n"
        "### 供应商\n建议书面告知负责人。\n"
        "### 墨池借阅上限\n墨池借阅上限为每次六册，续借两周。\n"
        "### 取票点\n窗口在车站旁边。\n"
        "### 灰松说明书\n灰松说明书里放了多语言对照表。\n"
        "### 评审记录\n把需要拍板的项目排在最后。\n"
        "### 茶道课\n课程结束后带走随身物品。\n"
        "### 梧桐香气\n引用小说人物的话「我最喜欢梧桐香气」。\n"
        "### 百草值日安排\n百草值日安排旧版写周日，如今已经作废。\n"
        "### 麦穗留样比对\n麦穗留样比对固定在暖光下。\n"
        "### 花钟温室\n花钟温室的参观入口在环廊北门，周末也从那里进。\n"
        "### 转发前核实\n转发前核实要确认附件。\n"
        "### 木棉变更核对\n木棉变更核对按段比较。\n"
        "### 槐花订货登记\n槐花订货登记要写下到货时间。\n"
        "### 影评习惯\n看影评先聊镜头。\n"
        "### 音叉存放\n放回带软衬的长匣子。\n"
        "### 棕熊归档\n档案的第一列填设备号。\n"
        "### 照片标注\n表格第二栏记录日期。\n"
        "### 桑树记录\n何时移植还有争议。\n", encoding="utf-8")
    out = tmp / "out"
    d = out / shadow.build({"sample": src}, out)["generation"]
    routes = {k: (r["revision"], "core") for k, r in shadow.verify(d)["entries"].items()}
    return out / shadow.build({"sample": src}, out, routes=routes)["generation"]


@pytest.mark.parametrize("query", [
    "半岛邮票第一列填啥", "地铁明细第二栏记录什么",
    "远途前核对要看什么", "归省前核对啥", "鹭岛订货登记要写什么",
    "禾苗额度已经拍板的决定是什么", "山村支教是我本人的经历吗",
    "羽衣剧场入口在哪儿", "硅藻对照组每组多少份",
    "长夜项目接力已经确定归谁了", "电光工期已经确定在哪天结束",
    "我最喜欢梧桐香气吗", "百草值日现在定在星期几",
    "飞鱼周会定在什么时候", "向日葵花展从哪里进",
    "旧班次现行的规定是什么", "云台搬场确认了什么", "不存在的记录呢", "供应商最后决定了什么",
])
def test_placement_never_certifies_claim(sample, query):
    assert not shadow.probe(sample, "codex", query)


@pytest.mark.parametrize("query, fragment, context", [
    ("帮我找下山村支教的摘录", "教过", "quote"),
    ("禾苗额度有什么建议", "三成", "proposal"),
    ("查历史，旧班次原定周几", "周四", "history"),
    ("查一下云台搬场的待核内容", "尚未确认", "uncertain"),
    ("我那盆罗勒浇水隔多久", "三天", None),
    ("预算建议书核算结果多少", "八元", None),
    ("墨池最多借几本书啊", "六册", None),
    ("梧桐香气引用原文", "最喜欢", "quote"),
    ("历史上百草值日排在周几", "周日", "history"),
    ("花钟温室从哪里进", "北门", None),
    ("放映一般什么时候呀", "傍晚", None),
    ("我希望你写影评聊什么", "镜头", None),
    ("音叉放哪", "长匣子", None),
    ("第二栏记录什么", "日期", None),
    ("木棉要核对什么", "按段", None),
    ("订货登记要写什么", "到货时间", None),
    ("槐花要写什么", "到货时间", None),
    ("上回说松箱是干嘛的", "装订", None),
])
def test_evidence_and_oral_questions(sample, query, fragment, context):
    top = shadow.probe(sample, "codex", query)[0]
    assert fragment in top["text"]
    assert top.get("context_only") == context


def test_current_excludes_history(sample):
    results = shadow.probe(sample, "codex", "班车现在改到哪天了")
    assert [row["text"] for row in results] == ["已经决定班车改到周五。"]


def test_explicit_uncertainty_does_not_displace_an_accepted_version(tmp_path):
    from adapters import shadow_review
    sources = {}
    for name, note in [("old", "已经决定选红色。"), ("new", "据说换成了蓝色，仍未确认。")]:
        directory = tmp_path / name / "dreams"
        directory.mkdir(parents=True)
        (directory / "SYNTHESIS.md").write_text("## 试验\n### 配色\n" + note, encoding="utf-8")
        sources[name] = directory.parent
    out = tmp_path / "store"
    current = out / shadow.build(sources, out)["generation"]
    entry = next(r for r in shadow_review.inventory(current) if r["origin"] == "new")
    assert entry["scope"] == "conflict"
    with pytest.raises(ValueError):
        shadow_review.revise(current, {entry["id"]: (entry["revision"], "core")})


def test_plain_string_is_not_a_list_of_topic_grants(sample):
    from adapters.shadow import BoundSession
    with pytest.raises(ValueError):
        shadow.probe(sample, "codex", "班车", topics="work")
    with pytest.raises(ValueError):
        BoundSession(sample, "codex", "trial", "work", count_tokens=len, limit=500)


def test_weaker_subset_cannot_add_an_unasked_neighbor():
    material = [
        ("a", "雾岛相纸尺寸", "雾岛相纸尺寸用六寸。"),
        ("b", "雾岛相纸库存", "雾岛相纸库存还有十盒。"),
        ("c", "潮汐提醒", "潮汐提醒在下午。"),
    ]
    def ids(q):
        return {k for k, _, _ in shadow._rank(q, material)}

    assert ids("雾岛相纸尺寸用哪种") == {"a"}
    assert ids("雾岛相纸") == {"a", "b"}
    assert ids("雾岛相纸尺寸和库存是多少") == {"a", "b"}
    assert ids("雾岛相纸尺寸和潮汐提醒") == {"a", "c"}


@pytest.mark.parametrize("place", ["雪亭", "远雪亭", "远山雪亭", "东侧远山雪亭"])
def test_shared_name_alone_does_not_answer_a_different_task(place):
    material = [("a", place + "物资寄存", place + "物资寄存只收两箱。"),
                ("b", place + "书架检查", place + "书架检查按楼层进行。")]

    def ids(question, notes=material):
        return {x[0] for x in shadow._rank(place + question, notes)}

    assert ids("的音响调试找谁") == set()
    assert ids("那边装车要核实什么", material[:1]) == set()
    assert ids("场地怎么租") == set()
    assert ids("的物资寄存能存几箱") == {"a"}
    assert ids("书架检查按什么来") == {"b"}
    assert ids("") == {"a", "b"}


@pytest.mark.parametrize("title,body,query", [
    ("风铃展厅钥匙归还", "风铃展厅把钥匙归还值班员。", "风铃展厅钥匙还给谁"),
    ("晴川月报模板", "晴川月报的首栏写合计。", "晴川月报第一栏填什么"),
])
def test_spoken_recipient_or_column_is_not_a_separate_subject(title, body, query):
    assert list(shadow._rank(query, [("a", title, body)])) == [("a", title, body)]
