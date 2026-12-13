"""Independent, bounded file-level checks for the multi-application pipeline."""
import csv
from decimal import Decimal,InvalidOperation
from html.parser import HTMLParser
import io
from pathlib import Path
import re
import unicodedata
import xml.etree.ElementTree as ET

from flowcraft.execution.file_policy import Denied,Conflict

from flowcraft.artifacts.office_package import MAX_DOCUMENT, R, S, W, open_office_package
from flowcraft.artifacts.word_document import open_literal_word_document


def records(rows,*,max_amount=1000000):
    if not 1<=len(rows)<=100:raise Denied('Table requires 1 to 100 data rows')
    result=[]
    for row in rows:
        if len(row)!=2:raise Denied('Table requires exactly two columns')
        category=str(row[0]).strip();raw=str(row[1]).strip()
        if (not 1<=len(category)<=80 or category[0] in '=+-@'
                or any(unicodedata.category(c) in {'Cc','Cf'} or c in '*?~' for c in category)):
            raise Denied('Category contains unsupported characters')
        if not re.fullmatch(r'-?\d+(?:\.\d{1,2})?',raw):raise Denied('Amount requires a bounded two-decimal number')
        amount=Decimal(raw)
        if not -max_amount<=amount<=max_amount:raise Denied('Amount exceeds the bound')
        result.append((category,amount.quantize(Decimal('.01'))))
    return result


def read_csv(path):
    raw=Path(path).read_bytes()
    if len(raw)>32768:raise Denied('CSV exceeds the byte bound')
    rows=list(csv.reader(io.StringIO(raw.decode('utf-8-sig'))))
    if not rows or rows[0]!=['category','amount']:raise Denied('CSV headers must be category,amount')
    return records(rows[1:])


def totals(rows):
    result={}
    for category,amount in rows:result[category]=result.get(category,Decimal('0.00'))+amount
    return result


class _Table(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True);self.count=0;self.depth=0;self.rows=[];self.row=None;self.cell=None
    def handle_starttag(self,tag,attrs):
        if tag=='table':
            self.count+=1;self.depth+=1
            if self.depth>1:raise Denied('Nested tables are not supported')
        elif self.depth and tag=='tr':self.row=[]
        elif self.depth and tag in ('td','th'):self.cell=[]
        elif self.cell is not None and tag in ('script','style'):raise Denied('Active table content is not supported')
    def handle_data(self,data):
        if self.cell is not None:self.cell.append(data)
    def handle_endtag(self,tag):
        if tag=='table':self.depth-=1
        elif self.depth and tag in ('td','th') and self.cell is not None:
            if self.row is None:raise Denied('Malformed table row')
            self.row.append(''.join(self.cell).strip());self.cell=None
        elif self.depth and tag=='tr' and self.row is not None:
            self.rows.append(self.row);self.row=None


def read_html(path):
    raw=Path(path).read_bytes()
    if len(raw)>32768:raise Denied('HTML exceeds the byte bound')
    parser=_Table();parser.feed(raw.decode('utf-8-sig'))
    if parser.count!=1 or not parser.rows or parser.rows[0]!=['category','amount']:
        raise Denied('HTML requires one category,amount table')
    return records(parser.rows[1:])


def _xlsx_amount(raw,*,max_amount=1000000):
    """Excel's numeric XML can contain binary-float tails around exact cents."""
    try:
        amount=Decimal(raw)
        if not amount.is_finite() or not -max_amount<=amount<=max_amount:raise ValueError
        normalized=amount.quantize(Decimal('.01'))
        if abs(amount-normalized)>Decimal('1e-9'):raise ValueError
        return normalized
    except (InvalidOperation,TypeError,ValueError):
        raise Conflict('Workbook amount is not a bounded two-decimal value') from None


def _read_workbook(path):
    with open_office_package(path) as archive:
        workbook=ET.fromstring(archive.read('xl/workbook.xml'))
        relations={r.attrib['Id']:r.attrib['Target'] for r in ET.fromstring(archive.read('xl/_rels/workbook.xml.rels'))}
        sheets={s.attrib['name']:relations[s.attrib['{'+R+'}id']] for s in workbook.find('{'+S+'}sheets')}
        if set(sheets)!={'Data','Summary'}:raise Denied('Workbook must contain only Data and Summary')
        shared=[]
        if 'xl/sharedStrings.xml' in archive.namelist():
            shared=[''.join(e.itertext()) for e in ET.fromstring(archive.read('xl/sharedStrings.xml'))]
        def cells(sheet):
            target=sheets[sheet].replace('\\','/')
            member=target.lstrip('/') if target.startswith('/') else 'xl/'+target
            if '..' in Path(member).parts:raise Denied('Workbook relationship path is unsafe')
            table={};formulas={}
            for cell in ET.fromstring(archive.read(member)).iter('{'+S+'}c'):
                coordinate=cell.attrib['r'];value=cell.find('{'+S+'}v');kind=cell.attrib.get('t','')
                if coordinate in table or not re.fullmatch(r'[AB][1-9]\d{0,2}',coordinate):
                    raise Denied('Workbook contains unexpected or duplicate cells')
                if kind=='s':text=shared[int(value.text)]
                elif kind=='inlineStr':text=''.join(cell.find('{'+S+'}is').itertext())
                else:text=value.text if value is not None and value.text is not None else ''
                table[coordinate]=text
                formula=cell.find('{'+S+'}f')
                if formula is not None:formulas[coordinate]=formula.text or ''
            return table,formulas
        data,data_formulas=cells('Data');summary,formulas=cells('Summary')
        if data.get('A1')!='category' or data.get('B1')!='amount' or data_formulas:
            raise Denied('Workbook Data headers or cell types differ')
        indices=sorted({int(re.search(r'\d+$',c).group()) for c in data if re.fullmatch(r'[AB]\d+',c)}-{1})
        if indices!=list(range(2,len(indices)+2)):raise Denied('Workbook Data rows must be contiguous')
        rows=records([(data.get('A'+str(i),''),format(_xlsx_amount(data.get('B'+str(i),'')),'.2f')) for i in indices])
        if set(data)!={col+str(i) for col in 'AB' for i in range(1,len(rows)+2)}:
            raise Denied('Workbook Data cells differ from the fixed table')
        expected=totals(rows)
        if summary.get('A1')!='category' or summary.get('B1')!='total':raise Conflict('Workbook Summary headers differ')
        observed={}
        for i in range(2,len(expected)+2):
            category=summary.get('A'+str(i));amount=_xlsx_amount(summary.get('B'+str(i),''),max_amount=100000000)
            if category in observed:raise Conflict('Workbook totals are invalid')
            observed[category]=amount
            formula=f'SUMIF(Data!A2:A{len(rows)+1},A{i},Data!B2:B{len(rows)+1})'
            if formulas.get('B'+str(i),'')!=formula:
                raise Conflict('Workbook group total differs from the fixed SUMIF formula')
        total_row=len(expected)+2
        if (observed!=expected or summary.get('A'+str(total_row))!='TOTAL'
                or _xlsx_amount(summary.get('B'+str(total_row),''),max_amount=100000000)!=sum(expected.values())
                or formulas.get('B'+str(total_row),'')!=f'SUM(Data!B2:B{len(rows)+1})'):
            raise Conflict('Workbook cached totals differ from the input data')
        if (set(summary)!={col+str(i) for col in 'AB' for i in range(1,total_row+1)}
                or set(formulas)!={'B'+str(i) for i in range(2,total_row+1)}):
            raise Denied('Workbook Summary cells differ from the fixed table')
        return rows,list(observed.items())


def read_workbook(path):
    return _read_workbook(path)[0]


def read_workbook_summary(path):
    """Validated category totals in their actual worksheet order, without TOTAL."""
    return _read_workbook(path)[1]


def report_rows(path):
    tables=list(open_literal_word_document(path).iter('{'+W+'}tbl'))
    if len(tables)!=1:raise Conflict('Word report must contain one summary table')
    return [[''.join(t.text or '' for t in cell.iter('{'+W+'}t'))
             for cell in row.findall('{'+W+'}tc')] for row in tables[0].findall('{'+W+'}tr')]


def verify_local_table_output(source, output):
    if Path(output).stat().st_size > MAX_DOCUMENT:
        raise Conflict('Application output exceeds its bound')
    if read_csv(output) != read_html(source):
        raise Conflict('Browser data differs from the source table')
