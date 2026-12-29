import json
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
import run_v6 as R


class Local:
    def __init__(self,folder):
        self.folder=folder
        self.known=self.n=0
        self.prefix=[]
    def request(self,tag,kw,timeout):
        messages=kw['input']
        if tag.endswith('draft') and len(messages)==1:
            x=dict(type='function_call',name='read_skill',arguments='{}',call_id='one')
        elif tag.endswith('draft') and len(messages)==4:
            x=dict(type='function_call',name='write_file',arguments=json.dumps(dict(path='output/daily.csv',content='test')),call_id='two')
        else:
            if not tag.endswith('draft'):
                self.prefix.append(json.dumps(messages[:-1]))
            x=dict(type='message',role='assistant',content=[])
        return NS(output=[x],status='completed',usage=NS(input_tokens=10,output_tokens=10))


class Paired(unittest.TestCase):
    def test_forks(self):
        with tempfile.TemporaryDirectory() as td:
            client=Local(Path(td))
            R.block(client,('events','E1',2026122301,'BCA'))
            self.assertEqual(len(client.prefix),3)
            self.assertEqual(len(set(client.prefix)),1)
            f=next(Path(td).glob('*/block.json'))
            row=json.loads(f.read_text())
            self.assertEqual(list(row['branches']),list('BCA'))
            for arm in row['branches'].values():
                self.assertEqual(arm['files'],row['draft']['files'])
    def test_balanced(self):
        self.assertEqual(len({x[:3] for x in R.plan()}),60)
        self.assertTrue(all(sorted(x[3])==list('ABC') for x in R.plan()))

class Analysis(unittest.TestCase):
    def test_paired_differences(self):
        from analyze_v6 import contrast
        def pair(x,y):
            return dict(B=dict(success=x),A=dict(success=y))
        rows=[pair(True,False)]*5+[pair(False,True),pair(True,True),pair(False,False)]
        self.assertEqual(contrast(rows,'B','A'),dict(n=8,gain=5,loss=1,pp=50,p=0.21875))
        self.assertIsNone(contrast([],'B','A')['p'])
    def test_prior_budget_blocks_transport(self):
        with tempfile.TemporaryDirectory() as td:
            l=R.Ledger(Path(td),None,prior=5.95)
            try:
                with self.assertRaisesRegex(RuntimeError,'budget_or_stopped'):
                    l.request('test',{'max_output_tokens':4096},1)
                self.assertEqual(l.n,0)
            finally:R.STOP.clear()
