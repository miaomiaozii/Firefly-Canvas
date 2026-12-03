"""#559: only numeric summaries are excluded, with physical Excel row provenance."""
from io import BytesIO
from zipfile import ZipFile

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.routers.api_excel_import import router
from excel_importer import XlsxParser
from plan_ir import build_plan_ir
from plan_ir.agent_preview import project_workbook
from plan_ir.row_classifier import looks_like_task_row
from plan_ir.text_utils import join_row
from tests.test_excel_importer import _repack, make_xlsx_bytes


@pytest.mark.parametrize(('row', 'has_header', 'is_task'), [
    pytest.param(['含合计三件套装，白底正面图'], False, True, id='body-without-header'),
    pytest.param(['主图1', '含合计三件套装，白底正面图'], True, True, id='body-with-header'),
    pytest.param(['合计三件套装主图', '白底正面图'], True, True, id='title-starts-with-total'),
    pytest.param(['总计 12 张', '白底正面图'], True, True, id='prefix-with-requirement'),
    pytest.param(['1', '总计三件套装场景图'], True, True, id='not-first-nonempty'),
    pytest.param(['', '合计：'], True, False, id='bare-label-with-colon'),
    pytest.param(['  ', '总计 12 张'], True, False, id='label-with-count'),
    pytest.param(['合计', '12', '6 张图'], True, False, id='counts-in-other-cells'),
])
def test_summary_requires_a_leading_total_without_requirement_text(row, has_header, is_task):
    assert looks_like_task_row(row, join_row(row), has_header) is is_task


SHEET = '图片方案'


def _workbook_with_merged_cells():
    rows = [
        ['序号', '任务名称', '画面需求', '提示词'],
        [1, '主图1', '含合计三件套装，白底正面图'],
        [None, '合计三件套装主图', '白底正面图'],
        [None, '合计：', 12],
        [],
        [None, '总计 12 张', None, '使用自然光拍摄'],
        [None, '总计三件套装主图，白底正面图'],
        [],
        [None, '总计 12 张'],
        [None, '合计：'],
        [2, '主图2', '场景图'],
    ]
    data = make_xlsx_bytes({SHEET: rows})
    part = 'xl/worksheets/sheet1.xml'
    with ZipFile(BytesIO(data)) as workbook:
        sheet = workbook.read(part)
    merges = b'<mergeCells count="2"><mergeCell ref="B7:C7"/><mergeCell ref="B9:C9"/></mergeCells>'
    return _repack(data, {part: sheet.replace(b'</worksheet>', merges + b'</worksheet>')})


def _expected_skips(*row_numbers):
    return [{'source_row': f'{SHEET}!{row}', 'skip_reason': 'summary'} for row in row_numbers]


def test_excel_preview_keeps_title_body_and_merged_tasks():
    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        response = client.post('/api/excel/import-plan', files={'file': ('fixture.xlsx', _workbook_with_merged_cells())})
    assert response.status_code == 200
    plan = response.json()
    assert [task['name'] for task in plan['tasks']] == [
        '1', '合计三件套装主图', '总计 12 张', '总计三件套装主图，白底正面图', '2',
    ]
    assert '含合计三件套装，白底正面图' in plan['tasks'][0]['requirements']
    assert plan['tasks'][2]['base_prompt'] == '使用自然光拍摄'
    assert plan['skipped_rows'] == _expected_skips(4, 9, 10)


def test_agent_workbook_projection_reports_the_same_true_summaries():
    parsed = XlsxParser(_workbook_with_merged_cells(), literal_only=True).parse()
    plan = project_workbook(parsed, None)
    assert [task['source_row'] for task in plan['tasks']] == [f'{SHEET}!{n}' for n in (2, 3, 6, 7, 11)]
    assert plan['excluded'] == _expected_skips(4, 9, 10)


def test_summary_in_headerless_block_is_neither_prompt_text_nor_an_image_count():
    data = make_xlsx_bytes({SHEET: [
        ['模块1 共2张图'], ['展示两个角度的产品细节'], [], ['总计 12 张图'],
    ]})
    plan = build_plan_ir('fixture.xlsx', XlsxParser(data).parse()).to_dict()
    assert len(plan['tasks']) == 2
    assert all('总计' not in task['requirements'] for task in plan['tasks'])
    assert plan['skipped_rows'] == _expected_skips(4)
