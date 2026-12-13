"""Operation names and modes shared by Office and its workflow adapter."""
from typing import Literal


EXCEL_COMBINE = 'excel.combine'
EXCEL_ANALYZE = 'excel.analyze'
EXCEL_TABLE_TOOLS = frozenset({EXCEL_COMBINE, EXCEL_ANALYZE})
MAX_OFFICE_SOURCE_BYTES = 4 * 1024 * 1024
WORD_COMPOSE = 'word.compose'
WORD_SOURCE_SUFFIXES = frozenset({'.txt', '.md', '.csv', '.xlsx'})
WORD_MATERIALS = {'text': 'text_sha256', 'table': 'table_sha256', 'image': 'image_sha256'}
WORD_MATERIAL_SUFFIXES = {'text': frozenset({'.txt', '.md'}), 'table': frozenset({'.csv', '.xlsx', '.json'}),
                          'image': frozenset({'.png', '.jpg', '.jpeg'})}
STAGED_OFFICE_TOOLS = EXCEL_TABLE_TOOLS | {WORD_COMPOSE}
ExcelAnalysis = Literal['group_sum', 'difference', 'above_threshold']
