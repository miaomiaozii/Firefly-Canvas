import pytest

from app.services.generation_failures import redact_failure_detail


@pytest.mark.parametrize('reason', [
    '参考图分辨率过高请缩小后再试一次谢谢合作好吗',
    '图片像素总数超出最大限制（当前尺寸：8064x4536=36578304像素，最大允许…',
    'éK' * 12,
], ids=['continuous-chinese', 'pixel-count', 'non-ascii-case-folding'])
def test_587_provider_reason_survives_unchanged(reason):
    assert redact_failure_detail(reason) == reason


@pytest.mark.parametrize('secret', [
    '0123456789abcdef0123456789abcdef01234567',
    'sk-example_0123456789ABCDEFGHIJKLMN',
    'abCD-_12+/xyZ0987pq=',
], ids=['hex', 'sk', 'ascii-symbols-at-threshold'])
def test_587_redacts_only_secret_between_adjacent_chinese_fragments(secret):
    before = '参考图分辨率过高请缩小后再试一次谢谢合作好吗'
    after = '图片像素总数超出最大限制请缩小原图之后再次提交'
    assert redact_failure_detail(before + secret + after) == before + '[redacted]' + after


@pytest.mark.parametrize('labelled_secret', [
    'bEaReR\u00a0short-credential',
    'Basic abcd',
    'https://provider.invalid/file?signature=mock',
    '服务商ApiKey="测试密钥"',
    'token=mock',
], ids=['bearer-unicode-space', 'basic', 'url', 'named-unicode-key', 'named-token'])
def test_587_recognized_secret_forms_still_redact(labelled_secret):
    assert redact_failure_detail(f'原因：{labelled_secret} 请重试。') == '原因：[redacted] 请重试。'


def test_587_keeps_explicit_matching_redaction_and_output_limit():
    assert len('abCD-_12+/xyZ0987pq') == 19
    assert redact_failure_detail('abCD-_12+/xyZ0987pq') == 'abCD-_12+/xyZ0987pq'
    assert redact_failure_detail('原因：短密钥；请重试。', sensitive=('短密钥',)) == '原因：[redacted]；请重试。'
    assert redact_failure_detail('检查。' * 200) == ('检查。' * 200)[:500]
