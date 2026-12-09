"""
Tests for the JSON extractor module.
"""

from core.llm.json_extractor import extract_json_dict_sync, validate_extraction_result


def test_extract_json_dict_simple() -> None:
    """Test extracting a simple JSON object."""
    test_json = '{"key": "value"}'
    result = extract_json_dict_sync(test_json)
    assert result == {"key": "value"}


def test_extract_json_dict_with_markdown() -> None:
    """Test extracting JSON from markdown code block."""
    test_json = '```json\n{"key": "value"}\n```'
    result = extract_json_dict_sync(test_json)
    assert result == {"key": "value"}


def test_extract_json_dict_with_text() -> None:
    """Test extracting JSON from text with surrounding content."""
    test_json = 'Here is the result:\n```json\n{"key": "value"}\n```\nEnd of result.'
    result = extract_json_dict_sync(test_json)
    assert result == {"key": "value"}


def test_extract_json_dict_with_broken_json() -> None:
    """Test extracting and fixing broken JSON."""
    test_json = '```json\n{key: "value",}\n```'
    result = extract_json_dict_sync(test_json)
    assert result == {"key": "value"}


def test_extract_json_dict_with_empty_input() -> None:
    """Test handling empty input."""
    result = extract_json_dict_sync("")
    assert result is None


def test_extract_json_dict_with_non_json() -> None:
    """Non-JSON text falls through to the intelligent default (strategy 8)."""
    result = extract_json_dict_sync("This is not JSON")
    assert result is not None
    assert validate_extraction_result(result)
    assert result["reasoning"].startswith("Intelligent default")
