from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter


INPUT_FILL = PatternFill('solid', fgColor='C4DFFF')
REFERENCE_FILL = PatternFill('solid', fgColor='E4E7EC')
INPUT_HEADER = PatternFill('solid', fgColor='DFEDFC')
REFERENCE_HEADER = PatternFill('solid', fgColor='F2F4F7')
INPUT_BORDER = Border(bottom=Side(style='medium', color='4F83C2'))
REFERENCE_BORDER = Border(bottom=Side(style='thin', color='A8B2BF'))
HEADER_FONT = Font(bold=True, color='24384F')


def add_fill_instructions(guide):
    for label, fill in (
        ('蓝色单元格按需填写或修改。', INPUT_FILL),
        ('灰色内容无需填写。支持新增行的模板，按各表说明填写新增资料。', REFERENCE_FILL),
    ):
        guide.append([label])
        guide.cell(guide.max_row, 1).fill = fill


def mark_columns(sheet, *, reference=(), prefilled=(), header_row=1):
    headers = sheet[header_row]
    last_row = sheet.max_row
    sheet.row_dimensions[header_row].height = 26
    for header in headers:
        is_reference = header.value in reference
        fill = REFERENCE_FILL if is_reference else INPUT_FILL
        header.fill = REFERENCE_HEADER if is_reference else INPUT_HEADER
        header.border = REFERENCE_BORDER if is_reference else INPUT_BORDER
        header.font = HEADER_FONT
        header.alignment = Alignment(horizontal='left', vertical='center', wrap_text=True)
        sheet.column_dimensions[header.column_letter].fill = fill
        for index in range(header_row + 1, last_row + 1):
            cell = sheet.cell(index, header.column)
            cell.fill = REFERENCE_FILL if header.value in prefilled and cell.value not in (None, '') else fill


def mark_reference_sheet(sheet):
    sheet.insert_rows(1)
    mark_columns(sheet, reference={cell.value for cell in sheet[2]}, header_row=2)
    sheet.sheet_properties.tabColor = '475569'
    if sheet.max_column > 1:
        sheet.merge_cells(start_row=1, start_column=1, end_row=1, end_column=sheet.max_column)
    note = sheet.cell(1, 1, '目录仅供查阅，无需填写')
    note.fill = REFERENCE_HEADER
    note.font = Font(bold=True, color='24384F', size=12)
    note.alignment = Alignment(vertical='center')
    sheet.row_dimensions[1].height = 28
    sheet.freeze_panes = 'A3'
    if sheet.auto_filter.ref:
        sheet.auto_filter.ref = f'A2:{get_column_letter(sheet.max_column)}{sheet.max_row}'
