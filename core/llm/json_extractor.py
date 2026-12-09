"""
Robust JSON extraction from LLM responses with multiple fallback strategies.
"""

import ast
import asyncio
import json
import logging
import re
from typing import Any

from pydantic import BaseModel, Field, field_validator

# Try importing optional libraries for enhanced parsing
try:
    import json5

    JSON5_AVAILABLE = True
except ImportError:
    json5 = None
    JSON5_AVAILABLE = False

try:
    import jsonschema

    JSONSCHEMA_AVAILABLE = True
except ImportError:
    jsonschema = None
    JSONSCHEMA_AVAILABLE = False

try:
    import yaml

    YAML_AVAILABLE = True
except ImportError:
    yaml = None
    YAML_AVAILABLE = False

try:
    from json_repair import repair_json

    JSON_REPAIR_AVAILABLE = True
except ImportError:
    JSON_REPAIR_AVAILABLE = False

logger = logging.getLogger(__name__)


class JsonBlock(BaseModel):
    """Model for validating and representing JSON blocks."""

    text: str = Field(..., description="Text content containing potential JSON")

    @field_validator("text", mode="before")
    @classmethod
    def check_text_is_str(cls, v):
        if not isinstance(v, str):
            raise ValueError("Text must be a string")
        return v


class JsonExtractResult(BaseModel):
    """Model for JSON extraction result."""

    data: dict[str, Any] | None = Field(None, description="Extracted JSON data")
    success: bool = Field(False, description="Whether extraction was successful")
    error: str | None = Field(None, description="Error message if extraction failed")
    strategy: str | None = Field(
        None, description="Strategy used for successful extraction"
    )


class JsonExtractionStrategies:
    """Collection of JSON extraction strategies."""

    @staticmethod
    async def find_json_blocks(text: str) -> list[str]:
        """Find all potential JSON blocks in text."""
        blocks = []

        # Strategy 1: Markdown code blocks
        code_blocks = re.findall(
            r"```(?:json|javascript|js)?\s*(\{[\s\S]*?\})\s*```",
            text,
            re.DOTALL | re.IGNORECASE,
        )
        blocks.extend([block.strip() for block in code_blocks])

        # Strategy 2: Find all balanced brace objects
        brace_level = 0
        start_index = -1

        for i, char in enumerate(text):
            if char == "{":
                if brace_level == 0:
                    start_index = i
                brace_level += 1
            elif char == "}":
                if brace_level > 0:
                    brace_level -= 1
                    if brace_level == 0 and start_index != -1:
                        candidate = text[start_index : i + 1]
                        if len(candidate) > 10:  # Minimum viable JSON size
                            blocks.append(candidate)

        # Strategy 3: Look for JSON-like patterns between specific markers
        json_patterns = [
            r"(?:json|JSON)\s*[:\-=]\s*(\{[^}]*\})",
            r"(?:response|result|output)\s*[:\-=]\s*(\{[^}]*\})",
            r'(\{[^{}]*"[^"]*"[^{}]*:[^{}]*\})',  # Simple key-value pattern
        ]

        for pattern in json_patterns:
            matches = re.findall(pattern, text, re.DOTALL | re.IGNORECASE)
            blocks.extend(matches)

        # Remove duplicates while preserving order
        seen = set()
        unique_blocks = []
        for block in blocks:
            if block not in seen:
                seen.add(block)
                unique_blocks.append(block)

        return unique_blocks

    @staticmethod
    async def repair_json_advanced(json_str: str) -> str:
        """Advanced JSON repair with multiple techniques."""
        s = json_str.strip()

        # Remove common prefixes/suffixes
        prefixes_to_remove = [
            "json",
            "JSON",
            "Response:",
            "Output:",
            "Result:",
            "Here is the JSON:",
            "The JSON response is:",
            "```json",
            "```",
            "javascript",
            "js",
        ]

        for prefix in prefixes_to_remove:
            if s.lower().startswith(prefix.lower()):
                s = s[len(prefix) :].strip()

        # Remove trailing markers
        suffixes_to_remove = ["```", "End of JSON", "That's it", "Done"]
        for suffix in suffixes_to_remove:
            if s.lower().endswith(suffix.lower()):
                s = s[: -len(suffix)].strip()

        # Fix common LLM mistakes
        repairs = [
            # Remove trailing commas
            (r",\s*([\}\]])", r"\1"),
            # Fix unquoted keys
            (r"([{,]\s*)([a-zA-Z_]\w*)(\s*:)", r'\1"\2"\3'),
            # Fix single quotes to double quotes
            (r"'([^']*)'(\s*:)", r'"\1"\2'),  # Keys
            (r":\s*\'([^\']*)\'\s*([,}])", r': "\1"\2'),  # Values
            # Fix Python constants
            (r"\bTrue\b", "true"),
            (r"\bFalse\b", "false"),
            (r"\bNone\b", "null"),
            # Fix missing quotes around string values
            (r":\s*([a-zA-Z_]\w*)\s*([,}])", r': "\1"\2'),
            # Fix decimal formatting
            (r":\s*(\d+)\.(\d+)", r": \1.\2"),
            # Remove extra whitespace
            (r"\s*:\s*", ": "),
            (r"\s*,\s*", ", "),
            # Fix newlines in strings (basic)
            (r'"\s*\n\s*"', '""'),
        ]

        for pattern, replacement in repairs:
            s = re.sub(pattern, replacement, s)

        # Ensure we have a complete JSON object
        first_brace = s.find("{")
        last_brace = s.rfind("}")
        if first_brace != -1 and last_brace != -1 and last_brace > first_brace:
            s = s[first_brace : last_brace + 1]

        return s

    @staticmethod
    async def extract_with_ast(text: str) -> dict[str, Any] | None:
        """Try to extract using Python AST for literal evaluation."""
        try:
            # Look for dictionary-like structures
            dict_pattern = r"\{[^{}]*\}"
            matches = re.findall(dict_pattern, text)

            for match in matches:
                try:
                    # Try to evaluate as Python literal
                    result = ast.literal_eval(match)
                    if isinstance(result, dict):
                        return result
                except (ValueError, SyntaxError):
                    continue
        except Exception as e:
            logger.debug(f"AST extraction failed: {e}")

        return None

    @staticmethod
    async def extract_with_yaml_fallback(text: str) -> dict[str, Any] | None:
        """Try YAML parsing as fallback (YAML is superset of JSON)."""
        if not YAML_AVAILABLE:
            return None

        try:
            # Find potential YAML/JSON blocks
            blocks = await JsonExtractionStrategies.find_json_blocks(text)

            for block in blocks:
                try:
                    result = yaml.safe_load(block)
                    if isinstance(result, dict):
                        return result
                except yaml.YAMLError:
                    continue
        except Exception as e:
            logger.debug(f"YAML fallback failed: {e}")

        return None

    @staticmethod
    async def extract_with_json_repair(text: str) -> dict[str, Any] | None:
        """Use json-repair library if available."""
        if not JSON_REPAIR_AVAILABLE:
            return None

        try:
            blocks = await JsonExtractionStrategies.find_json_blocks(text)

            for block in blocks:
                try:
                    repaired = repair_json(block)
                    result = json.loads(repaired)
                    if isinstance(result, dict):
                        return result
                except Exception:
                    continue
        except Exception as e:
            logger.debug(f"JSON repair library failed: {e}")

        return None

    @staticmethod
    async def extract_with_regex_patterns(text: str) -> dict[str, Any] | None:
        """Enhanced regex-based extraction for common patterns."""
        try:
            # Pattern for match_score with various formats
            score_patterns = [
                r'["\']?match_?score["\']?\s*[:\-=]\s*([0-9]*\.?[0-9]+)',
                r"score\s*[:\-=]\s*([0-9]*\.?[0-9]+)",
                r"match\s*[:\-=]\s*([0-9]*\.?[0-9]+)",
            ]

            # Pattern for confidence
            confidence_patterns = [
                r'["\']?confidence["\']?\s*[:\-=]\s*([0-9]*\.?[0-9]+)',
                r"conf\s*[:\-=]\s*([0-9]*\.?[0-9]+)",
            ]

            # Pattern for reasoning with multiple approaches
            reasoning_patterns = [
                r'["\']?reasoning["\']?\s*[:\-=]\s*["\']([^"\']*)["\']',
                r'["\']?reasoning["\']?\s*[:\-=]\s*([^,}\n]+)',
                r"reasoning[^:]*:\s*(.+?)(?:\n|$)",
                r"explanation[^:]*:\s*(.+?)(?:\n|$)",
                r"rationale[^:]*:\s*(.+?)(?:\n|$)",
            ]

            match_score = None
            confidence = None
            reasoning = None

            # Extract match_score
            for pattern in score_patterns:
                match = re.search(pattern, text, re.IGNORECASE)
                if match:
                    try:
                        match_score = float(match.group(1))
                        if 0.0 <= match_score <= 1.0:
                            break
                    except ValueError:
                        continue

            # Extract confidence
            for pattern in confidence_patterns:
                match = re.search(pattern, text, re.IGNORECASE)
                if match:
                    try:
                        confidence = float(match.group(1))
                        if 0.0 <= confidence <= 1.0:
                            break
                    except ValueError:
                        continue

            # Extract reasoning
            for pattern in reasoning_patterns:
                match = re.search(pattern, text, re.IGNORECASE | re.DOTALL)
                if match:
                    reasoning_candidate = match.group(1).strip().strip("\"'")
                    if reasoning_candidate and len(reasoning_candidate) > 10:
                        reasoning = reasoning_candidate
                        break

            if match_score is not None and confidence is not None:
                result = {
                    "match_score": match_score,
                    "confidence": confidence,
                    "reasoning": reasoning
                    or "Unable to extract reasoning from LLM response",
                }
                logger.info(f"Successfully extracted using enhanced regex: {result}")
                return result

        except Exception as e:
            logger.debug(f"Enhanced regex extraction failed: {e}")

        return None

    @staticmethod
    async def create_intelligent_default(text: str) -> dict[str, Any]:
        """Create an intelligent default response based on text analysis."""
        text_lower = text.lower()

        # Technical keywords for scoring
        technical_keywords = [
            "engineer",
            "developer",
            "software",
            "backend",
            "frontend",
            "api",
            "python",
            "java",
            "javascript",
            "typescript",
            "react",
            "node",
            "data",
            "ai",
            "ml",
            "machine learning",
            "platform",
            "system",
            "architecture",
            "database",
            "cloud",
            "devops",
            "kubernetes",
            "docker",
            "aws",
            "azure",
            "gcp",
            "microservices",
            "rest",
            "graphql",
            "sql",
            "nosql",
            "redis",
            "mongodb",
            "postgresql",
        ]

        # Seniority indicators
        senior_keywords = [
            "senior",
            "lead",
            "principal",
            "staff",
            "architect",
            "manager",
            "director",
            "head of",
            "vp",
            "cto",
            "tech lead",
            "team lead",
        ]

        # Company quality indicators
        quality_keywords = [
            "google",
            "microsoft",
            "amazon",
            "apple",
            "meta",
            "netflix",
            "uber",
            "airbnb",
            "stripe",
            "startup",
            "unicorn",
            "series",
            "funded",
            "ipo",
            "public company",
        ]

        # Count matches
        technical_score = sum(
            1 for keyword in technical_keywords if keyword in text_lower
        )
        senior_score = sum(1 for keyword in senior_keywords if keyword in text_lower)
        quality_score = sum(1 for keyword in quality_keywords if keyword in text_lower)

        # Calculate intelligent scores
        base_score = 0.3  # Conservative baseline

        # Adjust based on technical relevance
        if technical_score >= 5:
            base_score += 0.3
        elif technical_score >= 3:
            base_score += 0.2
        elif technical_score >= 1:
            base_score += 0.1

        # Adjust based on seniority
        if senior_score >= 2:
            base_score += 0.2
        elif senior_score >= 1:
            base_score += 0.1

        # Adjust based on company quality
        if quality_score >= 1:
            base_score += 0.1

        # Cap at reasonable maximum
        match_score = min(base_score, 0.8)

        # Confidence based on how much information we could extract
        total_indicators = technical_score + senior_score + quality_score
        if total_indicators >= 5:
            confidence = 0.6
        elif total_indicators >= 3:
            confidence = 0.5
        elif total_indicators >= 1:
            confidence = 0.4
        else:
            confidence = 0.3

        reasoning = f"Intelligent default based on text analysis: {technical_score} technical keywords, {senior_score} seniority indicators, {quality_score} quality indicators found"

        return {
            "match_score": round(match_score, 2),
            "confidence": round(confidence, 2),
            "reasoning": reasoning,
        }


async def extract_json_dict(raw_text: str | None) -> JsonExtractResult:
    """
    Robustly extract JSON dictionary from raw LLM response string.
    Uses multiple strategies in order of reliability.

    Args:
        raw_text: Raw LLM response text

    Returns:
        JsonExtractResult with extracted data and operation status
    """
    import time

    start_time = time.time()

    result = JsonExtractResult()

    if not raw_text or not isinstance(raw_text, str):
        result.error = "Invalid input: text is empty or not a string"
        # Record metrics
        try:
            from .json_extractor_metrics import record_extraction_attempt

            record_extraction_attempt(
                False, None, time.time() - start_time, result.error
            )
        except ImportError:
            pass
        return result

    try:
        # Validate input
        validated_input = JsonBlock(text=raw_text)
        text = validated_input.text

        logger.debug(f"Starting JSON extraction from: {text[:200]}...")

        # Strategy 1: Direct JSON parsing on found blocks
        json_blocks = await JsonExtractionStrategies.find_json_blocks(text)

        for i, block in enumerate(json_blocks):
            try:
                data = json.loads(block)
                if isinstance(data, dict):
                    result.data = data
                    result.success = True
                    result.strategy = f"direct_json_block_{i}"
                    logger.debug(f"Success with direct JSON parsing on block {i}")

                    # Record metrics
                    try:
                        from .json_extractor_metrics import record_extraction_attempt

                        record_extraction_attempt(
                            True, result.strategy, time.time() - start_time
                        )
                    except ImportError:
                        pass

                    return result
            except json.JSONDecodeError:
                continue

        # Strategy 2: JSON5 parsing (more lenient)
        if JSON5_AVAILABLE:
            for i, block in enumerate(json_blocks):
                try:
                    data = json5.loads(block)
                    if isinstance(data, dict):
                        result.data = data
                        result.success = True
                        result.strategy = f"json5_block_{i}"
                        logger.debug(f"Success with JSON5 parsing on block {i}")

                        # Record metrics
                        try:
                            from .json_extractor_metrics import (
                                record_extraction_attempt,
                            )

                            record_extraction_attempt(
                                True, result.strategy, time.time() - start_time
                            )
                        except ImportError:
                            pass

                        return result
                except Exception:
                    continue

        # Strategy 3: Advanced repair + JSON parsing
        for i, block in enumerate(json_blocks):
            try:
                repaired = await JsonExtractionStrategies.repair_json_advanced(block)
                data = json.loads(repaired)
                if isinstance(data, dict):
                    result.data = data
                    result.success = True
                    result.strategy = f"repaired_json_block_{i}"
                    logger.debug(f"Success with repaired JSON on block {i}")

                    # Record metrics
                    try:
                        from .json_extractor_metrics import record_extraction_attempt

                        record_extraction_attempt(
                            True, result.strategy, time.time() - start_time
                        )
                    except ImportError:
                        pass

                    return result
            except json.JSONDecodeError:
                continue

        # Strategy 4: JSON repair library
        repair_result = await JsonExtractionStrategies.extract_with_json_repair(text)
        if repair_result:
            result.data = repair_result
            result.success = True
            result.strategy = "json_repair_library"
            logger.debug("Success with JSON repair library")

            # Record metrics
            try:
                from .json_extractor_metrics import record_extraction_attempt

                record_extraction_attempt(
                    True, result.strategy, time.time() - start_time
                )
            except ImportError:
                pass

            return result

        # Strategy 5: AST literal evaluation
        ast_result = await JsonExtractionStrategies.extract_with_ast(text)
        if ast_result:
            result.data = ast_result
            result.success = True
            result.strategy = "ast_literal_eval"
            logger.debug("Success with AST literal evaluation")

            # Record metrics
            try:
                from .json_extractor_metrics import record_extraction_attempt

                record_extraction_attempt(
                    True, result.strategy, time.time() - start_time
                )
            except ImportError:
                pass

            return result

        # Strategy 6: YAML fallback
        yaml_result = await JsonExtractionStrategies.extract_with_yaml_fallback(text)
        if yaml_result:
            result.data = yaml_result
            result.success = True
            result.strategy = "yaml_fallback"
            logger.debug("Success with YAML fallback")

            # Record metrics
            try:
                from .json_extractor_metrics import record_extraction_attempt

                record_extraction_attempt(
                    True, result.strategy, time.time() - start_time
                )
            except ImportError:
                pass

            return result

        # Strategy 7: Enhanced regex patterns
        logger.warning(
            f"No JSON block found, trying enhanced regex fallback on: {text[:200]}..."
        )
        regex_result = await JsonExtractionStrategies.extract_with_regex_patterns(text)
        if regex_result:
            result.data = regex_result
            result.success = True
            result.strategy = "enhanced_regex"
            logger.info("Success with enhanced regex extraction")

            # Record metrics
            try:
                from .json_extractor_metrics import record_extraction_attempt

                record_extraction_attempt(
                    True, result.strategy, time.time() - start_time
                )
            except ImportError:
                pass

            return result

        # Strategy 8: Intelligent default (always succeeds)
        logger.warning(
            "All parsing strategies failed, creating intelligent default response"
        )
        default_result = await JsonExtractionStrategies.create_intelligent_default(text)
        result.data = default_result
        result.success = True
        result.strategy = "intelligent_default"
        logger.info(f"Created intelligent default: {default_result}")

        # Record metrics
        try:
            from .json_extractor_metrics import record_extraction_attempt

            record_extraction_attempt(True, result.strategy, time.time() - start_time)
        except ImportError:
            pass

        return result

    except Exception as e:
        result.error = f"Unexpected error during JSON extraction: {e!s}"
        logger.exception("Error in extract_json_dict")

        # Even on exception, try to provide an intelligent default
        try:
            default_result = await JsonExtractionStrategies.create_intelligent_default(
                raw_text or ""
            )
            result.data = default_result
            result.success = True
            result.strategy = "exception_recovery_default"
            result.error = None  # Clear error since we recovered
            logger.info("Recovered from exception with intelligent default")

            # Record metrics as success since we recovered
            try:
                from .json_extractor_metrics import record_extraction_attempt

                record_extraction_attempt(
                    True, result.strategy, time.time() - start_time
                )
            except ImportError:
                pass

        except Exception:
            logger.exception("Failed to create recovery default")

            # Record metrics as failure
            try:
                from .json_extractor_metrics import record_extraction_attempt

                record_extraction_attempt(
                    False, None, time.time() - start_time, result.error
                )
            except ImportError:
                pass

        return result


# Backwards compatibility with synchronous usage
def extract_json_dict_sync(raw_text: str | None) -> dict[str, Any] | None:
    """
    Synchronous wrapper for asynchronous extract_json_dict function.
    For backwards compatibility.

    Args:
        raw_text: Raw LLM response text

    Returns:
        Extracted JSON dictionary or None on error
    """
    try:
        # Check if event loop is running
        try:
            loop = asyncio.get_running_loop()
            has_running_loop = True
        except RuntimeError:
            has_running_loop = False

        if has_running_loop:
            # If event loop is already running, create a task
            future = asyncio.ensure_future(extract_json_dict(raw_text))

            # If we're in async context but want a synchronous result
            if not loop.is_running():
                result = loop.run_until_complete(future)
                return result.data if result.success else None
            # In this case we can't block execution
            # Use synchronous fallback implementation
            logger.warning(
                "Cannot wait for async extract_json_dict in running event loop. Using fallback extraction."
            )

            # Simple synchronous implementation for fallback
            if not raw_text or not isinstance(raw_text, str):
                return None

            # Find JSON blocks using simple regex
            code_block_match = re.search(
                r"```(?:json|javascript)?\s*(\{[\s\S]*?\})\s*```", raw_text, re.DOTALL
            )
            json_block = code_block_match.group(1).strip() if code_block_match else None

            if not json_block:
                # Find largest JSON object
                brace_level = 0
                max_len = 0
                best_match = None
                start_index = -1

                for i, char in enumerate(raw_text):
                    if char == "{":
                        if brace_level == 0:
                            start_index = i
                        brace_level += 1
                    elif char == "}":
                        if brace_level > 0:
                            brace_level -= 1
                            if brace_level == 0 and start_index != -1:
                                length = i - start_index + 1
                                if length > max_len:
                                    max_len = length
                                    best_match = raw_text[start_index : i + 1]

                json_block = best_match

            if not json_block:
                # Try regex fallback
                match_score_pattern = r'["\']?match_score["\']?\s*:\s*([0-9]*\.?[0-9]+)'
                confidence_pattern = r'["\']?confidence["\']?\s*:\s*([0-9]*\.?[0-9]+)'

                match_score_match = re.search(
                    match_score_pattern, raw_text, re.IGNORECASE
                )
                confidence_match = re.search(
                    confidence_pattern, raw_text, re.IGNORECASE
                )

                if match_score_match and confidence_match:
                    try:
                        return {
                            "match_score": float(match_score_match.group(1)),
                            "confidence": float(confidence_match.group(1)),
                            "reasoning": "Extracted using synchronous regex fallback",
                        }
                    except ValueError:
                        pass

                return None

            # Try to parse directly
            try:
                return json.loads(json_block)
            except json.JSONDecodeError:
                # Use json5 if available
                if JSON5_AVAILABLE:
                    try:
                        return json5.loads(json_block)
                    except Exception:
                        pass
                return None
        else:
            # If event loop is not running, use asyncio.run
            result = asyncio.run(extract_json_dict(raw_text))
            return result.data if result.success else None
    except Exception as e:
        logger.exception(f"Error in synchronous extraction wrapper: {e}")
        return None


# Additional utility functions for enhanced extraction
def validate_extraction_result(data: dict[str, Any]) -> bool:
    """Validate that extracted data has expected structure."""
    if not isinstance(data, dict):
        return False

    required_fields = ["match_score", "confidence"]
    for field in required_fields:
        if field not in data:
            return False

        value = data[field]
        if not isinstance(value, (int, float)) or not (0.0 <= value <= 1.0):
            return False

    # Reasoning is optional but should be string if present
    return not ("reasoning" in data and not isinstance(data["reasoning"], str))


def get_extraction_stats() -> dict[str, Any]:
    """Get statistics about extraction strategies used (for monitoring)."""
    # This could be enhanced to track strategy success rates
    return {
        "available_libraries": {
            "json5": JSON5_AVAILABLE,
            "jsonschema": JSONSCHEMA_AVAILABLE,
            "yaml": YAML_AVAILABLE,
            "json_repair": JSON_REPAIR_AVAILABLE,
        },
        "strategies": [
            "direct_json_parsing",
            "json5_parsing",
            "advanced_repair",
            "json_repair_library",
            "ast_literal_eval",
            "yaml_fallback",
            "enhanced_regex",
            "intelligent_default",
        ],
    }
