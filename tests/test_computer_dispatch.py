"""GUI ownership is preserved even when graph nodes change Python threads."""
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from flowcraft.execution.file_policy import Conflict
from flowcraft.computer.thread_dispatch import ThreadBoundBackend
from flowcraft.computer.protocol import PreparedAction


def test_every_driver_and_prepared_callback_runs_on_the_original_owner_thread():
    owner=threading.get_ident();calls=[]
    def check(name):
        assert threading.get_ident()==owner;calls.append(name)
    def prepare(action,observation):
        check('prepare')
        return PreparedAction('fake','interaction',None,lambda:check('perform'),
            lambda after:(check('verify') or True),{'method':'fake'},
            dispatch_receipt=lambda:(check('dispatch_receipt') or {'owner':True}))
    backend=SimpleNamespace(check=lambda:check('check'),capture=lambda:(check('capture') or 'image'),
        prepare=prepare,close=lambda:(check('close') or {'confirmed':True}))
    driver=ThreadBoundBackend(backend)
    def graph():
        with ThreadPoolExecutor(max_workers=2) as pool:
            pool.submit(driver.check).result()
            assert pool.submit(driver.capture).result()=='image'
            op=pool.submit(driver.prepare,None,None).result()
            pool.submit(op.perform).result()
            assert pool.submit(op.dispatch_receipt).result()=={'owner':True}
            assert pool.submit(op.verify,None).result() is True
        return 'done'
    assert driver.run(graph)=='done'
    assert driver.close()=={'confirmed':True}
    assert calls==['check','capture','prepare','perform','dispatch_receipt','verify','close']


def test_owner_can_call_directly_but_foreign_thread_without_pump_is_rejected():
    driver=ThreadBoundBackend(SimpleNamespace(check=lambda:None))
    driver.check()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with pytest.raises(Conflict):pool.submit(driver.check).result()


def test_driver_error_is_relayed_without_changing_thread_or_retrying():
    calls=[]
    def capture():calls.append(threading.get_ident());raise Conflict('known test condition')
    driver=ThreadBoundBackend(SimpleNamespace(capture=capture))
    with pytest.raises(Conflict):driver.run(driver.capture)
    assert calls==[threading.get_ident()]


def test_model_job_failure_does_not_leave_the_dispatcher_running():
    driver=ThreadBoundBackend(SimpleNamespace())
    def fail():raise ValueError('local job failure')
    with pytest.raises(ValueError):driver.run(fail)
    assert driver.running is False


def test_dispatcher_cannot_be_started_by_another_thread_or_reentered():
    driver=ThreadBoundBackend(SimpleNamespace())
    with ThreadPoolExecutor(max_workers=1) as pool:
        with pytest.raises(Conflict):pool.submit(driver.run,lambda:None).result()
    def job():
        with pytest.raises(Conflict):driver.invoke(driver.run,lambda:None)
    driver.run(job)
