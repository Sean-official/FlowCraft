"""Background progress for Web polling; no foreground windows or input."""
from datetime import datetime, timezone
import json
from pathlib import Path
import uuid

from flowcraft.execution.file_policy import DesktopStopped
from flowcraft.records import atomic_json


class DesktopReporter:
    def __init__(self, directory: Path):
        self.directory = directory
        self.state_path = directory / 'state.json'
        self.cancel_path = directory / 'stop.flag'

    def check(self):
        if self.cancel_path.exists():
            raise DesktopStopped('Operator stopped background control')


class WebDesktopReporter(DesktopReporter):
    """Record background progress for Web polling; never claim native visibility."""
    def update(self,step,total,detail,*,status='running',allow_stopped=False,action=None,
               action_kind='prepare',application=None,steps=None,**kwargs):
        if not 1<=total<=12 or not 0<=step<=total:
            raise ValueError('Background progress step is outside the supported range')
        if kwargs.get('target_rect') is not None:
            raise ValueError('Private desktop coordinates cannot highlight the user screen')
        if not allow_stopped:self.check()
        previous=json.loads(self.state_path.read_text(encoding='utf-8'))
        if previous.get('delivery')!='web':
            raise ValueError('Background progress requires a Web session')
        state={**previous,'seq':previous['seq']+1,'step':step,'total':total,
               'detail':str(detail)[:180],'status':status,'action':str(action or detail)[:72],
               'action_kind':action_kind,'application':str(application or '后台应用')[:72],
               'steps':list(steps or previous['steps']),'target_rect':None,
               'updated_utc':datetime.now(timezone.utc).isoformat()}
        atomic_json(self.state_path,state)
        with (self.directory/'events.jsonl').open('a',encoding='utf-8') as output:
            output.write(json.dumps({'seq':state['seq'],'step':step,'total':total,'action':state['action'],
                                    'status':status,'delivery':'web','rendered':False},ensure_ascii=False)+'\n')


class BackgroundSession(WebDesktopReporter):
    """No native window/process: status and frames are presented by the Web UI."""
    def __init__(self,project_root,title,*,steps):
        directory=project_root/'.runtime/desktop'/str(uuid.uuid4())
        directory.mkdir(parents=True)
        super().__init__(directory)
        self.closed=False
        atomic_json(self.state_path,{'seq':0,'title':title,'step':0,'total':len(steps),
            'detail':'准备后台应用','status':'starting','background':True,'delivery':'web','steps':list(steps)})
    def finish(self,outcome='completed'):
        if self.closed:return
        previous=json.loads(self.state_path.read_text(encoding='utf-8'))
        self.update(previous['total'] if outcome=='completed' else previous['step'],previous['total'],
            {'completed':'后台执行完成，产物已核验','stopped':'已停止后续后台动作','failed':'后台执行失败，请核对记录'}[outcome],
            status=outcome,allow_stopped=True)
        self.close()
    def close(self):self.closed=True
