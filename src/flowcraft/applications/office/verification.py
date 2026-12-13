"""Verify generated Excel, Word, and PDF bytes against the staged inputs."""
from pathlib import Path
import re

from flowcraft.applications.office.order_verification import (
    read_csv, read_workbook, read_workbook_summary, report_rows, totals,
)
from flowcraft.artifacts.office_package import MAX_DOCUMENT
from flowcraft.artifacts.word_document import read_word_text
from flowcraft.execution.file_policy import Conflict, Denied


def verify_office_output(tool,source,output):
    if Path(output).stat().st_size>MAX_DOCUMENT:raise Conflict('Application output exceeds its bound')
    if tool=='excel.summarize':
        expected,observed=read_csv(source),read_workbook(output)
        if observed!=expected:raise Conflict('Excel data differs from its CSV input')
    elif tool=='excel.orders_summary':
        from flowcraft.applications.office.order_operations import read_orders_csv
        expected=[(category,amount) for _,status,category,amount in read_orders_csv(source) if status=='completed']
        if read_workbook(output)!=expected:raise Conflict('Excel filtered rows differ from the completed orders')
        values=[amount for _,amount in read_workbook_summary(output)]
        if values!=sorted(values,reverse=True):raise Conflict('Excel order summary is not descending')
    elif tool=='excel.export_csv':
        from flowcraft.applications.office.order_operations import read_summary_csv
        expected=read_workbook_summary(source);observed=read_summary_csv(output)
        values=[amount for _,amount in observed]
        if (len(observed)!=len(expected) or dict(observed)!=dict(expected)
                or values!=sorted(values,reverse=True)):
            raise Conflict('Exported CSV differs from its workbook summary')
    elif tool in {'excel.combine', 'excel.analyze'}:
        from flowcraft.applications.office.table_operations import verify_excel_table
        verify_excel_table(tool, source, output)
    elif tool=='word.compose':
        from flowcraft.applications.office.document_operations import verify_word_document
        verify_word_document(source, output)
    elif tool=='word.report':
        rows=read_workbook(source);text=read_word_text(output)
        if '资料汇总报告' not in text or 'TOTAL' not in text:raise Conflict('Word report is missing required sections')
        groups=totals(rows)
        expected=[['分类','金额'],*[[category,format(amount,'.2f')] for category,amount in groups.items()],
                  ['TOTAL',format(sum(groups.values()),'.2f')]]
        if report_rows(output)!=expected:raise Conflict('Word report classification/amount pairs differ')
    elif tool=='word.export_pdf':
        from flowcraft.applications.office.document_operations import validate_pdf_source
        validate_pdf_source(source)
        raw=Path(output).read_bytes()
        if not raw.startswith(b'%PDF-') or b'%%EOF' not in raw[-2048:] or not re.search(rb'/Type\s*/Page\b',raw):
            raise Conflict('Word PDF structure is invalid')
    else:raise Denied('Unknown application operation')
    return {'verifier':tool,'verified':True}
