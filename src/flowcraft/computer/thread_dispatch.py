"""Keep GUI/COM references on one owner thread while a graph uses workers."""
from __future__ import annotations
import queue
import threading

from flowcraft.execution.file_policy import Conflict
from flowcraft.computer.protocol import PreparedAction


class ThreadBoundBackend:
    """The creating thread pumps calls; model/network work may run elsewhere.

    Win32 Desktop and UIA/COM objects are thread-affine. Never serialize their
    references or accidentally execute a graph node on the main input Desktop.
    """
    def __init__(self,backend):
        self.backend=backend;self.owner=threading.get_ident();self.calls=queue.Queue();self.running=False
    def invoke(self,operation,*args):
        if threading.get_ident()==self.owner:return operation(*args)
        if not self.running:raise Conflict('Computer GUI owner thread is not servicing requests')
        done=threading.Event();ticket={'operation':operation,'args':args,'done':done}
        self.calls.put(ticket)
        while not done.wait(.05):
            if not self.running:raise Conflict('Computer GUI dispatcher stopped')
        if 'error' in ticket:raise ticket['error']
        return ticket.get('result')
    def run(self,job):
        if threading.get_ident()!=self.owner or self.running:raise Conflict('Computer dispatcher owner mismatch')
        outcome={};finished=threading.Event();self.running=True
        def work():
            try:outcome['result']=job()
            except BaseException as error:outcome['error']=error
            finally:finished.set()
        thread=threading.Thread(target=work,name='computer-graph',daemon=True);thread.start()
        try:
            while not finished.is_set() or not self.calls.empty():
                try:ticket=self.calls.get(timeout=.05)
                except queue.Empty:continue
                try:ticket['result']=ticket['operation'](*ticket['args'])
                except BaseException as error:ticket['error']=error
                finally:ticket['done'].set()
        finally:self.running=False
        thread.join(.5)
        if 'error' in outcome:raise outcome['error']
        return outcome.get('result')
    def check(self):return self.invoke(self.backend.check)
    def can_reuse_frame(self, capture):
        check = getattr(self.backend, 'can_reuse_frame', None)
        return callable(check) and self.invoke(check, capture)
    def capture(self):return self.invoke(self.backend.capture)
    def unchanged_wait_target(self, capture, target):
        check = getattr(self.backend, 'unchanged_wait_target', None)
        return callable(check) and self.invoke(check, capture, target)
    def prepare(self,action,observation):
        original=self.invoke(self.backend.prepare,action,observation)
        readback = original.readback_on_failure
        receipt = original.dispatch_receipt
        return PreparedAction(original.backend,original.effect,original.target,
            lambda:self.invoke(original.perform),lambda after:self.invoke(original.verify,after),dict(original.metadata),
            destination=original.destination,
            readback_on_failure=(lambda:self.invoke(readback)) if readback is not None else None,
            dispatch_receipt=(lambda:self.invoke(receipt)) if receipt is not None else None)
    def close(self):return self.invoke(self.backend.close)
