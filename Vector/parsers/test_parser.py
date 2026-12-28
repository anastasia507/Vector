import unittest
from lxml import html
from mirea_parser import candidates, exam_groups, number, unique_urls, validate, merge, CATALOG_URL

FIXTURE = '''<html><body><table><thead><tr><th>Код и направление подготовки</th><th>Профиль</th><th>Институт</th><th>Форма обучения</th><th>Стоимость за год</th><th>Бюджетных мест</th><th>Платных мест</th><th>Проходной балл бюджет 2025</th><th>Проходной балл платно 2025</th><th>Вступительные испытания</th></tr></thead><tbody>
<tr><td>09.03.04 Программная инженерия</td><td>Профиль А</td><td>Институт А</td><td>Очная</td><td>350 000 руб./год</td><td>50</td><td>100</td><td>260</td><td>160</td><td>Русский язык — 40<br>Математика — 40<br>Информатика — 46 или Физика — 40</td></tr>
<tr><td>09.03.04 Программная инженерия</td><td>Профиль Б</td><td>Институт А</td><td>Очно-заочная</td><td>250 000</td><td>0</td><td>20</td><td>—</td><td>150</td><td>Русский язык — 40<br>Математика — 40<br>Физика</td></tr>
</tbody></table></body></html>'''

class ParserTests(unittest.TestCase):
    def test_table(self):
        programs = unique_urls([p for p, _ in candidates(html.fromstring(FIXTURE), CATALOG_URL, 2026)])
        self.assertEqual(len(programs), 2)
        a, b = programs
        self.assertEqual(a.name,'Программная инженерия')
        self.assertEqual(a.price,350000)
        self.assertEqual(a.passing_score_year,2025)
        self.assertEqual(a.passing_score_paid,160)
        self.assertEqual(a.statistics[0].year,2025)
        self.assertEqual(a.exam_groups[2].required_count,1)
        self.assertEqual([o.min_score for o in a.exam_groups[2].options],[46,40])
        self.assertEqual(b.budget_places,0)
        self.assertIsNone(b.passing_score)
        self.assertEqual(b.form,'Очно-заочная')
        self.assertNotEqual(a.url,b.url)
        self.assertIsNone(b.exam_groups[-1].options[0].min_score)
        validate(programs,[])
    def test_choice(self):
        groups,warnings=exam_groups('Обязательные предметы:\nРусский язык (40)\nМатематика профильная — 40\nВыбрать 2 из 3\nФизика 40\nИнформатика 46\nХимия 40')
        self.assertFalse(warnings)
        self.assertEqual([g.required_count for g in groups],[1,1,2])
        self.assertEqual(len(groups[-1].options),3)
    def test_ambiguity(self):
        groups,warnings=exam_groups('Предметы по выбору:\nФизика\nИнформатика')
        self.assertFalse(groups)
        self.assertTrue(warnings)
    def test_numbers(self):
        self.assertIsNone(number('250–270'))
        self.assertEqual(number('0'),0)
        self.assertIsNone(number('—'))
    def test_dvi(self):
        groups,warnings=exam_groups('Русский язык 40\nДополнительное вступительное испытание творческой направленности 40')
        self.assertFalse(warnings)
        self.assertEqual(groups[-1].options[0].min_score,40)
    def test_failed_validation(self):
        with self.assertRaises(ValueError):
            validate([],[])
        with self.assertRaises(ValueError):
            validate([],['failed'])

if __name__ == '__main__':
    unittest.main()
