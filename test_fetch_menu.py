import unittest
from fetch_menu import parse_menu_changes


class MenuSectionsTest(unittest.TestCase):
    def test_lunch_inherits_its_group_without_leaking_to_next_date(self):
        html = '''<p>02.12.2026.</p><p>ДОРУЧАК – ПОГАЧИЦА.</p>
        <p>БУБАМАРА, КРЦКО ОРАШЧИЋ.</p><p>РУЧАК – ОСЛИЋ.</p>
        <p>02.12.2026.</p><p>ДОРУЧАК – ПРОЈА.</p>
        <p>СПОМЕНАК, ЛАНЕ.</p><p>РУЧАК – ОСЛИЋ.</p>
        <p>03.12.2026.</p><p>РУЧАК – САРМА.</p>'''
        entries = parse_menu_changes(html)['entries']
        self.assertEqual(entries[0]['meals'][1]['affected_units'], ['БУБАМАРА', 'КРЦКО ОРАШЧИЋ'])
        self.assertEqual(entries[1]['meals'][1]['affected_units'], ['СПОМЕНАК', 'ЛАНЕ'])
        self.assertEqual(entries[2]['meals'][0]['affected_units'], [])
        self.assertIsNot(entries[0]['meals'][0]['affected_units'], entries[0]['meals'][1]['affected_units'])

    def test_scoped_sections_and_split_heading(self):
        html = '''<article><div class="entry-content">
        <p>03.12.2026. ЧЕТВРТАК</p><p>РУЧАК – ОТВОРЕНА САРМА, ХЛЕБ.</p>
        <p style="color:blue">ЈЕЛОВНИК ЗА ВРТИЋЕ <strong>„ЗЛАТНА РИБИЦА“</strong> И „СПОМЕНАК“</p>
        <p>01.12.2026. УТОРАК</p><p>ДОРУЧАК – ПОГАЧИЦА.</p>
        <p>02.12.2026. СРЕДА</p><p>РУЧАК – ГУЛАШ.</p>
        <p style="color:blue">ЈЕЛОВНИК ЗА ВРТИЋЕ „СПОМЕНАК“ И <b>„КРЦКО ОРАШЧИЋ“</b></p>
        <p>01.12.2026. УТОРАК</p><p>ДОРУЧАК – ЈОГУРТ.</p>
        <p>ИЗМЕНА ЈЕЛОВНИКА</p><p>04.12.2026. ПЕТАК</p><p>РУЧАК – РИБА.</p>
        </div></article>'''
        entries = parse_menu_changes(html)['entries']
        self.assertEqual([e['date'] for e in entries], ['2026-12-03', '2026-12-01', '2026-12-04'])
        self.assertEqual(entries[0]['meals'][0]['notes'], [])
        self.assertEqual(entries[1]['meals'][0]['text'], 'ЈОГУРТ.')

    def test_latin_target_and_ordinary_unit_list(self):
        html = '''<p>01.12.2026.</p><p>РУЧАК – СУПА.</p><p>СПОМЕНАК, ЛАНЕ.</p>
        <p>JELOVNIK ZA VRTIĆ „Krcko Oraščić“</p><p>02.12.2026.</p><p>РУЧАК – РИБА.</p>'''
        entries = parse_menu_changes(html)['entries']
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0]['meals'][0]['affected_units'], ['СПОМЕНАК', 'ЛАНЕ'])


if __name__ == '__main__':
    unittest.main()
