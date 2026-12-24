import json
from pathlib import Path
import tempfile
import unittest
from series_budget import check


class Series(unittest.TestCase):
    def test_multi(self):
        with tempfile.TemporaryDirectory() as tmp:
            d=Path(tmp)
            (d/'ledger.json').write_text('{}')
            (d/'roots.json').write_text('{"a":"one","b":"three"}')
            def add(day, thread, turn, key, n=10):
                folder=d/day
                folder.mkdir(exist_ok=True)
                p=folder/('log-'+thread+'.jsonl')
                with p.open('a') as f:
                    f.write(json.dumps(dict(type='token_usage_record',payload=dict(
                        thread_id=thread,turn_id=turn if thread!='c' else 'nested',
                        root_turn_id=turn,response_id=key,usage=dict(input_tokens=n,
                        cached_input_tokens=6,output_tokens=2,total_tokens=n+2))))+'\n')
                return p
            add('01','a','old','0')
            add('01','a','one','1')
            add('02','a','two','2')
            add('02','b','three','3')
            child=add('02','c','two','4')
            add('02','c','two','4')
            self.assertEqual(check(d,d,1,2,['c'])['used'],48)
            self.assertFalse(check(d,d,50000000,2,[])['admit'])
            with self.assertRaises(ValueError):
                check(d,d,1,2,['missing'])
            add('02','c','two','4',11)
            with self.assertRaises(ValueError):
                check(d,d,1,2,[])
            child.unlink()
            with self.assertRaises(ValueError):
                check(d,d,1,2,[])
