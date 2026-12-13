"""Trusted, cache-local Office application references for normal COM cleanup.

The binary packet is a local COM capability. It is never a task argument,
report body, preview or export. Only the owning Office worker creates it.
"""
import json
import os
from pathlib import Path

from flowcraft.execution.file_policy import Conflict,ReplayBlocked
from flowcraft.records import atomic_json

PACKET='office-com-reference.bin'
MANIFEST='office-com-reference.json'
MAX_PACKET=65536


def _binding(identity,request):
    return {'identity':dict(identity),'tool':request['tool'],'source':str(request['source']),
        'output':str(request['output']),'source_sha256':request['source_sha256']}


def _stream(packet):
    import pythoncom
    stream=pythoncom.CreateStreamOnHGlobal();stream.Write(packet);stream.Seek(0,0)
    return stream


def capture_application(directory,app,identity,request):
    import pythoncom
    directory=Path(directory);packet=directory/PACKET;manifest=directory/MANIFEST
    if packet.exists() or manifest.exists():raise ReplayBlocked('Office COM reference already exists')
    stream=pythoncom.CreateStreamOnHGlobal()
    pythoncom.CoMarshalInterface(stream,pythoncom.IID_IDispatch,app._oleobj_,pythoncom.MSHCTX_LOCAL,pythoncom.MSHLFLAGS_NORMAL)
    try:
        stream.Seek(0,0);raw=stream.Read(MAX_PACKET+1)
        if not raw or len(raw)>MAX_PACKET:raise Conflict('Office COM reference exceeds its bound')
        with packet.open('xb') as output:output.write(raw);output.flush();os.fsync(output.fileno())
        atomic_json(manifest,{'state':'ACTIVE','binding':_binding(identity,request),'size':len(raw),
            'context':'local','marshal_flags':'NORMAL'})
    except Exception:
        stream.Seek(0,0);pythoncom.CoReleaseMarshalData(stream)
        raise


def _saved(directory,identity,request,*,allow_failed=False):
    directory=Path(directory);packet=directory/PACKET;manifest=directory/MANIFEST
    if (manifest.is_symlink() or manifest.resolve()!=manifest or not manifest.is_file()
            or manifest.stat().st_size>8192):raise Conflict('Trusted Office COM reference manifest is missing')
    metadata=json.loads(manifest.read_text(encoding='utf-8'))
    if (metadata.get('binding')!=_binding(identity,request) or metadata.get('context')!='local'
            or metadata.get('marshal_flags')!='NORMAL'):
        raise Conflict('Office COM reference binding changed')
    if metadata['state'] in {'RELEASED','CONSUMED'}:return metadata,None
    if metadata['state']!='ACTIVE' and not (allow_failed and metadata['state']=='CONSUME_FAILED'):
        raise ReplayBlocked('Office COM reference consumption requires review')
    if (packet.is_symlink() or packet.resolve()!=packet or not packet.is_file()
            or not 0<packet.stat().st_size<=MAX_PACKET):raise Conflict('Trusted Office COM reference packet is missing')
    raw=packet.read_bytes()
    if len(raw)!=metadata['size']:raise Conflict('Office COM reference packet is incomplete')
    return metadata,raw


def restore_application(directory,identity,request):
    import pythoncom,win32com.client
    metadata,raw=_saved(directory,identity,request)
    if raw is None:raise ReplayBlocked('Office COM reference was already released')
    directory=Path(directory);manifest=directory/MANIFEST
    atomic_json(manifest,{**metadata,'state':'CONSUME_IN_FLIGHT'})
    try:interface=pythoncom.CoUnmarshalInterface(_stream(raw),pythoncom.IID_IDispatch)
    except Exception as error:
        atomic_json(manifest,{**metadata,'state':'CONSUME_FAILED','error_type':type(error).__name__})
        raise
    # NORMAL unmarshaling releases the packet; never CoRelease it again here.
    atomic_json(manifest,{**metadata,'state':'CONSUMED'})
    (directory/PACKET).unlink()
    return win32com.client.Dispatch(interface)


def release_application(directory,identity,request):
    import pythoncom
    directory=Path(directory);metadata,raw=_saved(directory,identity,request,allow_failed=True)
    if raw is None:return False
    manifest=directory/MANIFEST
    atomic_json(manifest,{**metadata,'state':'RELEASE_IN_FLIGHT'})
    pythoncom.CoReleaseMarshalData(_stream(raw))
    atomic_json(manifest,{**metadata,'state':'RELEASED'})
    (directory/PACKET).unlink()
    return True
