"""Compare the isolated calculator's observed values with a bound case file."""
from flowcraft.artifacts.data_reconciliation import encode_json
from flowcraft.artifacts.media_and_code import source_text
from flowcraft.artifacts.tabular_records import parse_json
from flowcraft.execution.failures import tagged
from flowcraft.execution.file_policy import Denied
from flowcraft.execution.isolated_compute import evaluate_cases


def _same_value(actual, expected):
    if isinstance(expected, list):
        return (isinstance(actual, list) and len(actual) == len(expected)
                and all(_same_value(a,b) for a,b in zip(actual,expected)))
    if isinstance(expected, dict):
        return (isinstance(actual, dict) and actual.keys() == expected.keys()
                and all(_same_value(actual[key],value) for key,value in expected.items()))
    return isinstance(actual,bool) == isinstance(expected,bool) and actual == expected


def check_cases(source, material, *, limit, check):
    program = source_text(source)
    if not program.strip() or len(program) > 8000:
        raise tagged(Denied('Select a bounded Python calculation program'), 'DATA_INPUT_INVALID', field='source')
    try:
        document = parse_json(material.decode('utf-8-sig'))
        cases = document.get('cases') if isinstance(document, dict) and set(document) == {'cases'} else document
        if not isinstance(cases,list) or not 1 <= len(cases) <= 128:
            raise ValueError
        for case in cases:
            if (not isinstance(case,dict) or not {'input','expected'} <= case.keys() <= {'input','expected','name'}
                    or not isinstance(case.get('name',''),str) or len(case.get('name','')) > 120):
                raise ValueError
    except (ValueError, RecursionError):
        raise tagged(Denied('Select 1–128 JSON cases containing input, expected and optionally name'),
                     'DATA_INPUT_INVALID', field='second_source') from None
    observed = evaluate_cases([case['input'] for case in cases], program, limit=limit, check=check)
    if not isinstance(observed,list) or len(observed) != len(cases):
        raise Denied('Case observations do not match the bound case count')
    results = []
    for index,(case,entry) in enumerate(zip(cases,observed,strict=True),1):
        check()
        if not isinstance(entry, dict) or set(entry) not in ({'actual'},{'error'}):
            raise Denied('Invalid case observation from isolated process')
        passed = 'actual' in entry and _same_value(entry['actual'],case['expected'])
        results.append({'index':index, **({'name':case['name']} if 'name' in case else {}),
                        'passed':passed,'expected':case['expected'], **entry})
    passed_count = sum(row['passed'] for row in results)
    return encode_json({'check':'python.cases','passed':passed_count == len(results),'total':len(results),
                        'passed_count':passed_count,'cases':results},limit)
