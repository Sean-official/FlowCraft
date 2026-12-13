"""Portable source and output declarations for native business-document operations."""
from flowcraft.artifacts.data_transform import DATA_SOURCE_SUFFIXES

ANALYSIS_SUFFIXES = {
    'data.chart': {'source': DATA_SOURCE_SUFFIXES, 'target': {'.png'}},
    'pdf.assemble': {'source': {'.pdf'}, 'second_source': {'.pdf'}, 'target': {'.pdf'}},
    'data.join': {'source': DATA_SOURCE_SUFFIXES, 'second_source': DATA_SOURCE_SUFFIXES, 'target': {'.json'}},
    'data.query': {'source': {'.db', '.sqlite', '.sqlite3'}, 'target': {'.json'}},
    'pdf.render_page': {'source': {'.pdf'}, 'target': {'.png'}},
    'ocr.read': {'source': {'.png', '.jpg', '.jpeg'}, 'target': {'.json'}},
    'xlsx.read_range': {'source': {'.xlsx'}, 'target': {'.json'}},
    'xlsx.update_cells': {'source': {'.xlsx'}, 'target': {'.xlsx'}},
    'docx.update_text': {'source': {'.docx'}, 'target': {'.docx'}},
}
OFFICE_REGION_EDITS = {'xlsx.update_cells', 'docx.update_text'}
ANALYSIS_LABELS = {
    'data.chart': ('绘制图表', '选择类别列和数值列，绘制条形图或饼图并保存为 PNG。支持 CSV、工作簿或 JSON 记录。'),
    'pdf.assemble': ('编排页面', '从一份或两份 PDF 中选页，按指定顺序合并为保留文字和矢量内容的静态 PDF。'),
    'data.join': ('关联表格', '在两张表中各指定一列，按相同的值匹配记录。结果包含匹配记录、两侧未匹配的行、重复值和对应关系。'),
    'data.query': ('查询数据库', '用只读 SQL 和查询参数读取独立的 SQLite 快照，返回表格记录。'),
    'pdf.render_page': ('页面转图片', '将 PDF 的指定页面保存为 PNG 图片。'),
    'ocr.read': ('识别图片文字', '使用本机 Tesseract 返回逐词文本、置信度和像素区域。'),
    'xlsx.read_range': ('读取单元格', '从 Excel 工作表中读取指定范围的值和公式，例如 A1 到 C10。'),
    'xlsx.update_cells': ('更新单元格', '按地址修改 Excel 工作表中的单元格并核对结果，保留公式与格式。'),
    'docx.update_text': ('替换文档文字', '在 Word 文档中按标题、表格单元格或唯一原文定位并替换文字，保留其他内容。'),
}
