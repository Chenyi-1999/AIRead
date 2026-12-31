import unittest

from acting import annotate, stock_directions
from make_script import chapter_events, check_events


class ProductionTests(unittest.TestCase):
    cast = {"n":{"name":"旁白"}, "a":{"name":"周舟"}, "b":{"name":"程默"}}

    def chapter(self):
        return dict(id="c",name="第一章",lines=[
            dict(id="s1",role="n",text="程默低声问道：",direction="按眼前的景象自然展开，依语义朗读。"),
            dict(id="s2",role="b",text="“你听见了吗？”",direction="按眼前的景象自然展开，依语义朗读。"),
            dict(id="s3",role="a",text="“你放心，我在这里。”",direction="按眼前的景象自然展开，依语义朗读。"),
            dict(id="s4",role="n",text="窗外的水声停了。",direction="少许发涩，如嗅到潮气。")])

    def test_editorial_split_and_local_speaker_evidence(self):
        c = self.chapter()
        special = dict(first="s2",last="s3",title="确认门外动静",summary="程默发问，周舟先出声安慰。",
                       evidence=["s2","s3"],phase="tension",participants=["周舟","程默"])
        events = chapter_events(c,self.cast,[special])
        check_events(events,c["lines"])
        self.assertEqual([(e["start"],e["end"]) for e in events],[(0,0),(1,2),(3,3)])
        stock = stock_directions([dict(c,id=str(i)) for i in range(15)])
        # Here an individual creative note only occurs in chapter one of the real corpus.
        stock.discard(c["lines"][3]["direction"].rstrip("。"))
        lines, marks = annotate(c,events,self.cast,{"stock_directions":stock})
        self.assertEqual(lines[-1]["direction"], c["lines"][-1]["direction"])
        self.assertNotIn("按眼前",lines[2]["direction"])
        self.assertTrue(any(m["speaker"]=="a" and m["after"]=="出声安慰" and m["line_id"]=="s3" for m in marks))
        with self.assertRaises(ValueError):
            chapter_events(c,self.cast,[special,special])
        with self.assertRaises(ValueError):
            chapter_events(c,self.cast,[dict(special,evidence=["s4"])])
