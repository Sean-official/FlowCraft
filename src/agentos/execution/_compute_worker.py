"""Trusted entry point passed to isolated Python, with one JSON envelope on stdin."""
import ast
import datetime
import json
import os
import socket
import sys


def main():
    # Check the view from inside the namespace before reading the bound material.
    if set(os.listdir('/')) - {'tmp', 'dev', 'lib64', 'lib', 'usr'} or any(
            name != 'lo' for _, name in socket.if_nameindex()):
        return 3
    task = json.load(sys.stdin)
    if task.get('probe') is True:
        print('isolated-v1')
        return 0
    allowed = {name: getattr(__import__('builtins'), name) for name in (
        'abs','all','any','bool','dict','enumerate','float','int','len','list','max','min',
        'range','round','sorted','str','sum','tuple','zip')}
    allowed['date_iso'] = datetime.date.fromisoformat
    methods = {'append','get','items','keys','values','strip','casefold','lower','upper','split','join',
               'startswith','endswith','replace','weekday','isoformat','days'}
    tree = ast.parse(task['program'], mode='exec')
    excluded = (ast.Import, ast.ImportFrom, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef, ast.With,
                ast.AsyncWith, ast.Try, ast.Global, ast.Nonlocal, ast.Lambda, ast.Yield, ast.YieldFrom,
                ast.While, ast.FormattedValue, ast.JoinedStr, ast.Set, ast.SetComp)
    for node in ast.walk(tree):
        if isinstance(node, excluded) or isinstance(node, ast.Name) and node.id.startswith('_'):
            return 2
        if isinstance(node, ast.Attribute) and (node.attr not in methods or not isinstance(node.ctx, ast.Load)):
            return 2
        if isinstance(node, ast.Call) and not (
                isinstance(node.func, ast.Name) and node.func.id in allowed or isinstance(node.func, ast.Attribute)):
            return 2
    compiled = compile(tree, '<calculation>', 'exec')
    def evaluate(data):
        context = {'__builtins__': allowed.copy(), 'data':data}
        exec(compiled, context, context)
        return json.dumps(context['result'], ensure_ascii=False, allow_nan=False).encode('utf-8')
    if 'cases' in task:
        # Compile once, and start each case with its own variables and input.
        result = bytearray(b'[')
        for index, data in enumerate(task['cases']):
            try:
                value = b'{"actual":' + evaluate(data) + b'}'
            except (ValueError, KeyError, IndexError, TypeError, ArithmeticError, NameError) as error:
                value = json.dumps({'error': type(error).__name__}).encode('ascii')
            result.extend((b',' if index else b'') + value)
            if len(result) >= task['limit']:
                return 2
        result.extend(b']')
    else:
        result = evaluate(task['data'])
    if len(result) > task['limit']:
        return 2
    sys.stdout.buffer.write(result)
    return 0


if __name__ == '__main__':
    try:
        code = main()
    except Exception:
        code = 2
    sys.exit(code)
