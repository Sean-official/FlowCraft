"""Bounded order-table inputs and fixed Excel COM operations.

Python validates literal input; Excel performs filtering, duplicate removal,
SUMIF calculation, sorting and CSV serialization. Outcome oracles live in
application_data and never supply reference totals to these operations.
"""
import csv
import io
from pathlib import Path
import re

from flowcraft.execution.file_policy import Denied
from flowcraft.applications.office.order_verification import records

ORDER_HEADERS=('order_id','status','category','amount')


def _csv_rows(path,headers):
    raw=Path(path).read_bytes()
    if len(raw)>32768:raise Denied('Table CSV exceeds the byte bound')
    try:rows=list(csv.reader(io.StringIO(raw.decode('utf-8-sig'))))
    except (UnicodeError,csv.Error):raise Denied('Table CSV is not valid UTF-8 CSV') from None
    if not rows or rows[0]!=list(headers):raise Denied('Table CSV headers differ from the registered operation')
    return rows[1:]


def read_orders_csv(path):
    rows=_csv_rows(path,ORDER_HEADERS)
    if not 1<=len(rows)<=100 or any(len(row)!=4 for row in rows):
        raise Denied('Orders require 1 to 100 four-column rows')
    identifiers=[row[0] for row in rows]
    if (len(set(identifiers))!=len(identifiers)
            or any(not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,47}',value) for value in identifiers)
            or any(row[1] not in {'completed','pending','cancelled'} for row in rows)):
        raise Denied('Order identity or status is invalid')
    values=records([(row[2],row[3]) for row in rows])
    completed={category for row,(category,_) in zip(rows,values) if row[1]=='completed'}
    if not completed:raise Denied('The registered order summary requires completed rows')
    if len({value.casefold() for value in completed})!=len(completed):
        raise Denied('Completed categories must be distinct without case')
    return [(row[0],row[1],category,amount) for row,(category,amount) in zip(rows,values)]


def read_summary_csv(path):
    # A group can contain all 100 individually bounded input amounts.
    return records(_csv_rows(path,('category','total')),max_amount=100000000)


def summarize_orders(app,bind_document,source,output,check,progress):
    rows=read_orders_csv(source)
    doc=bind_document(app.Workbooks.Add(-4167))
    raw=doc.Worksheets(1);raw.Name='Raw';last=len(rows)+1
    raw.Range('A1:C'+str(last)).NumberFormat='@'
    raw.Range('D2:D'+str(last)).NumberFormat='0.00'
    raw.Range('A1:D'+str(last)).Value2=(ORDER_HEADERS,
        *((identifier,status,category,float(amount)) for identifier,status,category,amount in rows))
    progress(3,'在 Excel 中筛选、汇总并排序订单')
    raw.Range('A1:D'+str(last)).AutoFilter(Field=2,Criteria1='completed')
    data=doc.Worksheets.Add(After=raw);data.Name='Data'
    data.Range('A1:A'+str(last)).NumberFormat='@'
    visible=raw.Range('C1:D'+str(last)).SpecialCells(12)  # xlCellTypeVisible
    target_row=1
    for index in range(1,int(visible.Areas.Count)+1):
        check();area=visible.Areas(index);count=int(area.Rows.Count)
        data.Range(f'A{target_row}:B{target_row+count-1}').Value2=area.Value2
        target_row+=count
    data_last=target_row-1
    # Only values came from Excel's filtered areas; Python does not choose rows.
    if data_last<2:raise Denied('Excel filtering produced no completed rows')
    if data_last<last:data.Range(f'A{data_last+1}:A{last}').Clear()
    summary=doc.Worksheets.Add(After=data);summary.Name='Summary'
    summary.Range('A1:B1').Value2=(('category','total'),)
    summary.Range('A2:A'+str(data_last)).NumberFormat='@'
    summary.Range('A2:A'+str(data_last)).Value2=data.Range('A2:A'+str(data_last)).Value2
    summary.Range('A1:A'+str(data_last)).RemoveDuplicates(Columns=(1,),Header=1)
    group_last=int(summary.Cells(summary.Rows.Count,1).End(-4162).Row)  # xlUp
    if group_last<data_last:summary.Range(f'A{group_last+1}:A{data_last}').Clear()
    def formulas():
        for index in range(2,group_last+1):
            check()
            summary.Cells(index,2).Formula=f'=SUMIF(Data!A2:A{data_last},A{index},Data!B2:B{data_last})'
    formulas();app.CalculateFull();check()
    summary.Range('A1:B'+str(group_last)).Sort(Key1=summary.Range('B2'),Order1=2,Header=1)
    # Preserve the fixed row-relative formula contract after Excel moved rows.
    formulas()
    total_row=group_last+1
    summary.Cells(total_row,1).Value2='TOTAL'
    summary.Cells(total_row,2).Formula=f'=SUM(Data!B2:B{data_last})'
    summary.Range('B2:B'+str(total_row)).NumberFormat='0.00'
    alerts=app.DisplayAlerts
    try:app.DisplayAlerts=False;raw.Delete()
    finally:app.DisplayAlerts=alerts
    raw=visible=area=None
    app.CalculateFull();check();progress(4,'保存并核验订单汇总工作簿')
    doc.SaveAs(str(output),FileFormat=51)


def export_summary_csv(app,bind_document,source,output,check,progress):
    # The source is the task-owned cache snapshot. Open read-only and only
    # mutate its in-memory workbook before saving the distinct new CSV.
    doc=bind_document(app.Workbooks.Open(str(source),UpdateLinks=0,ReadOnly=True,AddToMru=False))
    summary=doc.Worksheets('Summary')
    total_row=int(summary.Cells(summary.Rows.Count,1).End(-4162).Row)
    progress(3,'在 Excel 中导出分类汇总 CSV')
    app.CalculateFull();check()
    values=summary.Range('A1:B'+str(total_row-1))
    values.Value2=values.Value2  # Keep Excel's calculated values before deleting Data.
    summary.Rows(total_row).Delete()
    summary.Range('A1:B'+str(total_row-1)).Sort(Key1=summary.Range('B2'),Order1=2,Header=1)
    summary.Range('B2:B'+str(total_row-1)).NumberFormat='0.00'
    check();progress(4,'保存并核验 UTF-8 CSV')
    alerts=app.DisplayAlerts
    try:
        app.DisplayAlerts=False
        doc.Worksheets('Data').Delete()
        doc.SaveAs(str(output),FileFormat=62,AddToMru=False,Local=False)  # xlCSVUTF8
    finally:app.DisplayAlerts=alerts
