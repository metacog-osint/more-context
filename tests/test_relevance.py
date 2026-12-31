import json
import tempfile
import unicodedata
import unittest
from pathlib import Path

from pipeline import relevance
from pipeline.match import load_catalog


class FoldAndTermTests(unittest.TestCase):
    def test_fold_drops_case_and_accents(self):
        self.assertEqual(relevance.fold("Ucrânia İsrail Vénézuéla"), relevance.fold("ucrania israil venezuela"))

    def test_whole_word_unless_star(self):
        m = relevance.TermMatcher({"Z": ["iran*", "mali"]})
        self.assertTrue(m.hit("Z", "Iranian navy drills"))
        self.assertTrue(m.hit("Z", "Irán responde"))
        self.assertFalse(m.hit("Z", "Miranda wins in Tirana"))  # 'iran' inside a word
        self.assertTrue(m.hit("Z", "Troops in Mali"))
        self.assertFalse(m.hit("Z", "Malibu fire"))  # 'mali' is whole-word only

    def test_multi_word_and_hyphen(self):
        m = relevance.TermMatcher({"T": ["nord stream", "critical mineral*"]})
        self.assertTrue(m.hit("T", "Nord-Stream-Prozess beginnt"))
        self.assertTrue(m.hit("T", "Why critical minerals matter"))
        self.assertFalse(m.hit("T", "Critical thinking about minerals"))

    def test_scripts_without_word_boundaries(self):
        m = relevance.TermMatcher({"A": ["غزة", "乌克兰", "북한*"]})
        self.assertTrue(m.hit("A", "قصف على غزة اليوم"))
        self.assertTrue(m.hit("A", "وفي غزة"))  # Arabic prefix letter attached
        self.assertTrue(m.hit("A", "俄乌克兰谈判"))
        self.assertTrue(m.hit("A", "북한의 미사일 발사"))  # particle after the noun

    def test_unknown_entity_never_hits(self):
        self.assertFalse(relevance.TermMatcher({"A": ["x"]}).hit("B", "x"))

    def test_excluded_phrase_is_blanked_but_the_place_named_elsewhere_still_counts(self):
        m = relevance.TermMatcher({"S": ["sudan*"]}, {"S": ["south sudan*"]})
        self.assertFalse(m.hit("S", "South Sudan to start registration for first ever polls"))
        self.assertFalse(m.hit("S", "South Sudanese refugees return home"))
        self.assertFalse(m.hit("S", "south-sudan-ruling-party-nominee-shot-dead"))  # URL words (zone violence)
        self.assertTrue(m.hit("S", "Sudan and South Sudan agree on oil transit fees"))
        self.assertTrue(m.hit("S", "South Sudanese flee fighting in Sudan's Kordofan"))
        self.assertTrue(m.hit("S", "Sudan's army retakes El Fasher"))
        self.assertTrue(relevance.TermMatcher({"S": ["sudan*"]}).hit("S", "South Sudan votes"))  # no exclude given

    def test_catalog_excludes_south_sudan_in_each_language(self):
        m = relevance.TermMatcher()
        for headline in ("South Sudan ruling party nominee shot dead", "Le Soudan du Sud reporte ses élections",
                         "Elecciones en Sudán del Sur", "Sud Sudan, elezioni rinviate", "Güney Sudan'da seçim",
                         "Выборы в Южном Судане", "Вибори у Південному Судані", "انتخابات جنوب السودان",
                         "南苏丹选举推迟", "Dél-Szudán választás", "Sudão do Sul adia eleições"):
            self.assertFalse(m.hit("13_Sudan", headline), headline)
        for headline in ("RSF drone strike on Port Sudan", "الجيش السوداني يسترد مدينة في السودان",
                         "Soudan : les FSR prennent El-Fasher", "Судан: бои в Дарфуре", "Sudan and South Sudan sign deal"):
            self.assertTrue(m.hit("13_Sudan", headline), headline)
        self.assertLessEqual(set(m.ex) | set(m.ex_accents), m.entities)  # every exclusion belongs to an entity that has terms

    def check(self, entity, on, off):
        m = relevance.TermMatcher()
        for headline in on:
            self.assertTrue(m.hit(entity, headline), headline)
        for headline in off:
            self.assertFalse(m.hit(entity, headline), headline)

    def test_a_term_with_an_equals_sign_is_compared_with_its_accents(self):
        m = relevance.TermMatcher({"S": ["=biển đông", "spratly"]}, {"S": ["=biển đông đúc"]})
        self.assertTrue(m.hit("S", "Trật tự hàng hải ở Biển Đông"))
        self.assertTrue(m.hit("S", unicodedata.normalize("NFD", "Trật tự hàng hải ở Biển Đông")))  # split accents
        self.assertTrue(m.hit("S", "SPRATLY patrol"))  # the other terms still ignore case and accents
        for headline in ("Nam Bộ mưa dông, biển động mạnh", "Giá xăng dầu biến động", "Bãi biển đông đúc", "bien dong"):
            self.assertFalse(m.hit("S", headline), headline)

    def test_south_china_sea_terms(self):
        self.check("08_South_China_Sea", (
            "中国海警在南海执法", "菲中南海緊張再升溫", "海南提出打造南海区域国际应急救援合作前沿", "中国军方通报美军舰驶入南沙仙宾礁附近海域",
            "中國海警護航非法漁船", "Bão trên Biển Đông", "Tăng cường tuần tra ở Trường Sa",
            "China declares nature reserve at Scarborough Shoal", "Un avion près du récif de Scarborough",
            "WZ-7 đến gần bãi cạn Scarborough", "Tensions in the South China Sea",
            "南海形势研讨会在海口举行-南海网",  # names the sea as well as the website
        ), (
            "海口举办旅游博览会-南海网", "絕命中南海引熱議", "工行支持海南海上风电产业发展", "威海南海新区：朝赏海日东升",
            "南海农商行IPO第六次中止", "全省首个会客厅在佛山市南海区揭牌", "广州南沙打开海上文旅新空间", "颱風逼近 最快明晚發海警",
            "Nam Bộ mưa dông, biển động mạnh", "Giá xăng dầu biến động", "Bãi biển đông nghịt khách", "Thị trường sa sút",
            "Joe Scarborough hosts Morning Joe", "Shark net at Perth's popular Scarborough Beach",
            "Woodside ships first LNG from Scarborough project",
        ))

    def test_mali_is_not_the_arabic_word_for_financial(self):
        self.check("12_Sahel_West_Africa", (
            "الجيش المالي يستعيد السيطرة على مدينة كيدال", "هجوم مسلح في مالي", "مالي: الجيش يعلن شن عمليات جوية", "انقلاب في النيجر",
            "马里军方打击武装分子", "Mali : l'armée reprend Kidal",
        ), (
            "وزير المالية: زيادة الإيرادات", "برنامج إنقاذ مالي عراقي", "استقبال رئيس ميانمار في ماليزيا", "索马里沿海发生袭击",
            "马里兰州州长讲话", "马里乌波尔重建",
        ))

    def test_sudan_is_not_a_sultan_and_the_red_sea_is_not_a_crowded_market(self):
        self.check("13_Sudan", ("苏丹中部遭无人机袭击", "蘇丹市集遭轟炸"), ("雪州苏丹劝告政治领袖", "丹苏丹华诞"))
        self.check("11_Iran_Red_Sea", ("红海局势升温", "也门政府军称收复红海港口城市"), ("家用增程SUV市场红海化", "闯进一片红海"))

    def test_catalog_terms_compile_and_cover_entities(self):
        m = relevance.TermMatcher()
        cat = load_catalog()
        ids = {e["id"] for e in cat["zones"] + cat["topics"]}
        retired = {r["id"] for r in cat.get("retired", [])}  # kept so older labelled sets still score
        self.assertEqual(m.entities, ids | retired)
        self.assertTrue(m.hit("01_Ukraine_Conflict", "Зеленський заявив"))
        self.assertTrue(m.hit("10_Israel_Gaza_Lebanon", "İsrail'de seçim"))


def row(entity, draw, label, articles=1, title="t"):
    return {"id": f"{entity}:{title}", "entity": entity, "draw": draw, "label": label,
            "articles": articles, "title": title, "url": "https://x.com/a"}


class ScoreTests(unittest.TestCase):
    def test_weights_scale_random_draw_to_population(self):
        rows = [row("Z", "top", "on"), row("Z", "random", "off"), row("Z", "random", "on")]
        w = relevance.weights(rows, {"entities": {"Z": {"stories": 21}}})
        self.assertEqual(w, [1.0, 10.0, 10.0])

    def test_precision_retention_weighted(self):
        rows = [row("Z", "top", "on", 5), row("Z", "random", "off"), row("Z", "random", "on"), row("Z", "random", "unclear")]
        w = relevance.weights(rows, {"entities": {"Z": {"stories": 7}}})  # random weight 2
        keep = [True, False, True, True]
        o = relevance.score(rows, w, keep)["overall"]
        self.assertEqual(o["stories"]["precision"], 1.0)   # kept: on 1 + on 2; the off story was dropped
        self.assertEqual(o["stories"]["off_removed"], 1.0)
        self.assertEqual(o["stories"]["retention"], 1.0)
        everything = relevance.score(rows, w, [True] * 4)["overall"]
        self.assertEqual(everything["stories"]["precision"], round(3 / 5, 3))      # on 1+2, off 2
        self.assertEqual(everything["articles"]["precision"], round(7 / 9, 3))     # on 5+2, off 2
        self.assertEqual(everything["unclear_share"], round(2 / 7, 3))

    def test_evaluate_refuses_unlabelled(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "set.jsonl"
            p.write_text(json.dumps(row("Z", "top", None)) + "\n", encoding="utf-8")
            (Path(d) / "set.population.json").write_text(json.dumps({"source": "s", "entities": {"Z": {"stories": 1}}}))
            with self.assertRaises(ValueError):
                relevance.evaluate(p, iters=0)

    def test_model_codings_become_methods(self):
        rows = [row("Z", "top", "on", title="a"), row("Z", "top", "off", title="b"), row("Z", "top", "on", title="c")]
        codings = {"Z:a": {"relevance": "on"}, "Z:b": {"relevance": "on"}, "Z:c": {"relevance": "unclear"}}
        m = relevance.methods(relevance.TermMatcher({"Z": ["zzz"]}), codings)
        self.assertEqual([m["gemini_on"](r) for r in rows], [True, True, False])
        self.assertEqual([m["gemini_on_or_unclear"](r) for r in rows], [True, True, True])
        self.assertEqual(relevance.agreement(rows + [row("Z", "top", "off", title="d")], codings),
                         {"off>missing": 1, "off>on": 1, "on>on": 1, "on>unclear": 1})

    def test_committed_set_is_fully_labelled(self):
        rows, pop = relevance.load_set(Path(__file__).resolve().parent.parent / "catalog" / "eval" / "relevance_v1.jsonl")
        self.assertEqual(len(rows), 278)
        self.assertTrue(all(r["label"] in ("on", "off", "unclear") for r in rows))
        self.assertTrue({r["entity"] for r in rows} <= set(pop["entities"]))


if __name__ == "__main__":
    unittest.main()
