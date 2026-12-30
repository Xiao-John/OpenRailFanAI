"""Semantic publication checks: identity-bound data, questions and knowledge."""
from __future__ import annotations

import unittest
from app.agent_v2.output import publish
from app.dates import railway_today
from app.repetition import detect

TODAY = railway_today().isoformat()


def schedule(code='G1', time='08:00', day=TODAY, station='北京南'):
    return {'kind':'train_schedule','status':'success','train_code':code,'date':day,
            'time_basis':'reference','schedule_type':'图定时刻','start_time':time,
            'from_station':station,'stops':[{'station':station,'start_time':time}]}


def fare(code='G1', amount='553', seat='二等座', day=TODAY):
    return {'kind':'ticket_fare','status':'success','train_code':code,'date':day,
            'from_station':'北京南','to_station':'上海虹桥','prices':[{'seat':seat,'amount':amount}]}


class OutputTests(unittest.TestCase):
    def test_supported_timetable_keeps_analysis_tables_and_followup(self):
        cards = [dict(schedule(), to_station='上海虹桥', arrive_time='11:24')]
        text = ('**G1 今天图定 08:00 发车，11:24 到达上海虹桥。**\n\n'
                '| 约见地点 | 建议 |\n|---|---|\n| 虹桥站内 | 可以考虑 |\n| 市区 | 换早一班 |\n\n'
                '从下车到约见只剩 36 分钟。建议提前 30 分钟到场。你约在哪儿？')
        for visible in (cards, []):
            result = publish(text, visible, evidence_cards=cards)
            self.assertEqual(text, result['answer'])
            self.assertFalse(result['degraded'])

    def test_an_appointment_in_the_next_clause_is_not_a_train_time(self):
        card = dict(schedule(), to_station="上海虹桥", arrive_time="11:24")
        text = "G1 在 11:24 到上海虹桥，离12点约见只有36分钟，打车预算100元。"
        self.assertEqual(publish(text, [card])["answer"], text)
        self.assertTrue(publish("G1 从北京南出发，12点到达上海虹桥。", [card])["degraded"])

    def test_reference_comparisons_versus_live_delay(self):
        cards = [{'kind':'train_schedule_batch', 'items':[schedule(), schedule('G936', '07:51')]}]
        text = ('G1 比 G936 晚走 9 分钟，只晚到 5 分钟。\n'
                '- 选 G1：可以晚 **9分钟**出发，只晚 **5分钟**到。\n'
                '- 选 G936：早到 **5分钟**。')
        self.assertEqual(publish(text, cards)['answer'], text)
        self.assertTrue(publish('G1今天晚了12分钟。', cards)['degraded'])

    def test_do_not_replace_good_prose_around_an_unsupported_claim(self):
        text = '我建议先看出站距离。G1今天09:00发车。\n\n### 备选\n也可以提前一天到。'
        result = publish(text, [schedule()])
        self.assertTrue(result['degraded'])
        self.assertNotIn('09:00', result['answer'])
        self.assertTrue(result['answer'].startswith('我建议先看出站距离。'))
        self.assertTrue(result['answer'].endswith('\n\n### 备选\n也可以提前一天到。'))
        self.assertEqual(publish('今天 G1 的时刻表没查到。可以按出站距离做准备。', [])['degraded'], False)

    def test_fare_analysis_and_snapshot_inventory(self):
        card = fare(seat='second_class')
        card['availability'] = {'status':'success', 'fetched_at':'10:00',
                                'seats':[{'seat':'二等座','availability':5,'status':'available'}]}
        text = ('G1 二等座 **553 元**，二等座仅剩 5 张。\n一等座有优势，但我想把 380 元差价留给住宿。'
                '如果需要办公，我才会加这 380 元上一等座。')
        self.assertEqual(text, publish(text, [card])['answer'])
        for invalid in ('G1今天二等座仅剩6张。', 'G1今天一等座仅剩5张。'):
            self.assertTrue(publish(invalid, [card])['degraded'])
        card['availability'].pop('fetched_at')
        self.assertTrue(publish('G1今天二等座仅剩5张。', [card])['degraded'])

    def test_specific_time_without_tools_is_replaced(self):
        for text in ('G1 今日08:00发车。','G1今天8点发车。','今天08:00发车。'):
            with self.subTest(text=text):
                result=publish(text,[])
                self.assertTrue(result['degraded'])
                self.assertNotIn('08:00',result['answer'])
                self.assertNotIn('8点',result['answer'])

    def test_questions_are_not_assertions(self):
        for text in ('请问您要查G1今天08:00的班次吗？','G1今天08:00发车吗？','请提供乘车日期，例如2026-12-06。','G1今天几点发车？'):
            with self.subTest(text=text):
                self.assertFalse(publish(text,[])['degraded'])

    def test_pure_knowledge_and_explicit_examples(self):
        for text in ('24小时制中08:00表示上午八点。','例如G1在08:00出发，这只是用于解释时刻格式的示例。',
                     '票价会随席别、区间和优惠变化。','中国铁路的车次用于识别列车，G1中的G是字头。',
                     '铁路里程与线路长度是不同口径。','票价100元表示需要支付100元。'):
            with self.subTest(text=text):
                self.assertFalse(publish(text,[])['degraded'])

    def test_matching_schedule_and_date_pass(self):
        self.assertIn('08:00', publish('G1今天图定08:00发车。',[schedule()])['answer'])
        self.assertIn(TODAY, publish(f'G1 {TODAY} 图定08:00发车。',[schedule()])['answer'])

    def test_times_are_bound_to_train_identity(self):
        cards=[schedule('G1','08:00'),schedule('G2','09:00')]
        self.assertTrue(publish('G1今天09:00发车。',cards)['degraded'])
        self.assertTrue(publish('G1今天08:00发车，G2今天08:00发车。',cards)['degraded'])
        self.assertIn('G2', publish('G1今天08:00发车，G2今天09:00发车。',cards)['answer'])

    def test_dates_are_bound_to_corresponding_train(self):
        cards=[schedule('G1','08:00','2026-12-05'),schedule('G2','08:00','2026-12-06')]
        self.assertTrue(publish('G1 2026-12-06 08:00发车。',cards)['degraded'])
        self.assertTrue(publish('G1 12月6日 08:00发车。',cards)['degraded'])
        self.assertIn('2026-12-05', publish('G1 2026-12-05 08:00发车。',cards)['answer'])

    def test_station_time_mismatch_rejected(self):
        card=schedule()
        card['stops'].append({'station':'上海虹桥','arrive_time':'12:00'})
        self.assertTrue(publish('G1在北京南12:00发车。',[card])['degraded'])

    def test_fares_bound_to_train_date_and_seat(self):
        cards=[fare('G1','553','二等座'),fare('G2','100','一等座')]
        text = 'G1今天二等座票价553元。'
        self.assertEqual(text, publish(text, cards)['answer'])
        self.assertTrue(publish('G1今天票价100元。',cards)['degraded'])
        self.assertTrue(publish('G1今天一等座票价553元。',cards)['degraded'])
        self.assertTrue(publish('G1明天二等座票价553元。',cards)['degraded'])

    def test_empty_or_failed_fare_does_not_authorize_amount(self):
        for status in ('empty','failed'):
            card=fare();card['status']=status
            self.assertTrue(publish('G1今天票价553元。',[card])['degraded'])
        card=fare();card.update(status='partial',fare_status='failed',availability={'status':'success'})
        result=publish('G1今天票价553元。',[card])
        self.assertTrue(result['degraded'])
        self.assertNotIn('553',result['answer'])

    def test_wrong_time_replaced_by_source_summary(self):
        result=publish('G1今天09:00发车。',[schedule()])
        self.assertTrue(result['degraded'])
        self.assertIn('08:00',result['answer'])
        self.assertNotIn('09:00',result['answer'])

    def test_reference_does_not_prove_actual_running_or_punctuality(self):
        for text in ('G1今天准点发车。','G1今天实际08:00发车。','G1今天已停运。','G1明天开行。'):
            with self.subTest(text=text):
                self.assertTrue(publish(text,[schedule()])['degraded'])
        self.assertFalse(publish('G1的图定时刻不代表实际开行。',[schedule()])['degraded'])

    def test_station_screen_receipts_support_their_own_train(self):
        observations=[{'results':[{'tool':'station.screen','status':'ok','data':{
            'station':'北京南','train_date':TODAY,'rows':[{'train':'G1','depart_time':'08:00'}]}}]}]
        self.assertIn('G1：出发 08:00', publish('G1今天08:00发车。',[],observations)['answer'])
        self.assertTrue(publish('G2今天08:00发车。',[],observations)['degraded'])

    def test_suffix_disclaimer_question_or_conditional_does_not_license_claim(self):
        for text in ('G1今天08:00发车，不代表准点到达。',
                     'G1今天08:00发车，你要坐吗？',
                     'G1今天08:00发车，如果你赶时间可以乘坐。',
                     '如果你想去北京，G1今天08:00发车。',
                     '例如，G1今天08:00发车。'):
            with self.subTest(text=text):
                result = publish(text, [])
                self.assertTrue(result['degraded'])
                self.assertNotIn('08:00', result['answer'])

    def test_bound_receipt_preserves_station_action_date_and_seat(self):
        result = publish('G1明早08:00从南京出发。', [schedule()])
        self.assertNotIn('南京', result['answer'])
        self.assertNotIn('明早', result['answer'])
        self.assertIn(TODAY, result['answer'])
        result = publish('G1今天08:00到达北京南。', [schedule()])
        self.assertIn('北京南 08:00 出发', result['answer'])
        self.assertNotIn('08:00 到达', result['answer'])
        result = publish('G1今天一等座票价100元。', [fare(amount='100')])
        self.assertIn('二等座 100 元', result['answer'])
        self.assertNotIn('一等座', result['answer'])

    def test_shared_repetition_guard(self):
        block='这是一段会连续重复的较长说明文字。'
        result=publish('开始。'+block*6,[])
        self.assertTrue(result['repeated'])
        self.assertIn('已在此截断',result['answer'])
        from app.pipeline.repetition import detect as legacy
        self.assertIs(legacy,detect)


if __name__=='__main__':
    unittest.main()
