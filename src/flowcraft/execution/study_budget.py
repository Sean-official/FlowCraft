"""Durable experiment-wide request ceilings. Unknown usage stops all later paid calls."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import uuid

from flowcraft.models.gateway import ModelError
from flowcraft.models.metering import public_metrics
from flowcraft.execution.control import BudgetExceeded


class StudyBudget:
    def __init__(self,directory,*,max_calls=180,max_tokens=500000,trial_calls=12,trial_tokens=65536,existing=False):
        self.path=Path(directory)/'model-budget.sqlite3'
        if existing:
            try:
                with closing(sqlite3.connect(self.path.resolve().as_uri()+'?mode=ro', uri=True)) as db:
                    row = db.execute('SELECT value FROM limits WHERE id=1').fetchone()
                    db.execute('SELECT id FROM requests LIMIT 0')
            except sqlite3.Error as error:
                raise ValueError('The existing project model budget could not be opened') from error
            if not row:
                raise ValueError('The project model budget has no recorded limits')
            self.limits = json.loads(row[0])
            return
        self.path.parent.mkdir(parents=True,exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute('CREATE TABLE IF NOT EXISTS requests(id TEXT PRIMARY KEY,trial TEXT,phase TEXT,state TEXT,reserved INTEGER,metrics TEXT,error_type TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS limits(id INTEGER PRIMARY KEY,value TEXT)')
            limits={'max_calls':max_calls,'max_tokens':max_tokens,'trial_calls':trial_calls,'trial_tokens':trial_tokens}
            db.execute('INSERT OR IGNORE INTO limits VALUES(1,?)',(json.dumps(limits),))
            self.limits=json.loads(db.execute('SELECT value FROM limits WHERE id=1').fetchone()[0])

    def usage(self,trial=None):
        with closing(sqlite3.connect(self.path)) as db:
            rows=db.execute('SELECT state,reserved,metrics FROM requests'+(' WHERE trial=?' if trial else ''),(trial,) if trial else ()).fetchall()
        usage={'calls':len(rows),'input_tokens':0,'output_tokens':0,'total_tokens':0,'charged_tokens':0,'unknown':False}
        for state,reserved,raw in rows:
            metrics=json.loads(raw) if raw else {};tokens=metrics.get('usage',{})
            known=state=='VERIFIED' and all(type(tokens.get(k)) is int and tokens[k]>=0 for k in ['input_tokens','output_tokens','total_tokens'])
            usage['unknown']|=not known
            usage['charged_tokens']+=tokens['total_tokens'] if known else reserved
            for key in ['input_tokens','output_tokens','total_tokens']:usage[key]+=tokens.get(key,0) if known else 0
        return usage

    def gateway(self,trial,gateway,phase):
        budget=self
        class Metered:
            def complete_json(self,prompt,*args,**kwargs):
                if args or kwargs.get('image_data_url') or kwargs.get('image_data_urls'):
                    raise ModelError('Study calls are limited to text')
                text = (prompt, kwargs.get('system_prompt') or '', kwargs.get('trailing_prompt') or '',
                        json.dumps(kwargs.get('schema') or {}, ensure_ascii=False))
                # Each UTF-8 byte bounds one text token. Reserve message framing and output separately.
                reserved = sum(len(value.encode('utf-8')) for value in text) + 1024 + kwargs.get('max_output_tokens', 1024)
                with closing(sqlite3.connect(budget.path,timeout=10)) as db,db:
                    db.execute('PRAGMA synchronous=FULL');db.execute('BEGIN IMMEDIATE')
                    total,local=budget.usage(),budget.usage(trial);limits=budget.limits
                    if total['unknown']:raise ModelError('A study request has unknown outcome/usage; no further paid calls')
                    if total['calls']>=limits['max_calls'] or total['charged_tokens']+reserved>limits['max_tokens']:
                        raise BudgetExceeded('Global study request/token ceiling reached')
                    if local['calls']>=limits['trial_calls'] or local['charged_tokens']+reserved>limits['trial_tokens']:
                        raise BudgetExceeded('Trial request/token ceiling reached')
                    id=str(uuid.uuid4());db.execute('INSERT INTO requests VALUES(?,?,?,?,?,?,?)',(id,trial,phase,'IN_FLIGHT',reserved,None,None))
                try:
                    value,metrics=gateway.complete_json(prompt,**kwargs)
                    safe = public_metrics(metrics)
                    usage = safe['usage']
                    if (not all(key in usage for key in ('input_tokens', 'output_tokens', 'total_tokens'))
                            or usage['total_tokens'] != usage['input_tokens'] + usage['output_tokens']
                            or usage['total_tokens'] > reserved):
                        raise ModelError('Provider usage could not be verified against the reservation')
                    with closing(sqlite3.connect(budget.path)) as db,db:
                        db.execute('UPDATE requests SET state=?,metrics=? WHERE id=?', ('VERIFIED', json.dumps(safe), id))
                    return value,metrics
                except Exception as error:
                    with closing(sqlite3.connect(budget.path)) as db,db:
                        db.execute('UPDATE requests SET state=?,error_type=? WHERE id=?',('UNKNOWN',type(error).__name__,id))
                    raise
        return Metered()
