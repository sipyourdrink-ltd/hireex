"""
Centralized logging configuration for HireEx Rebirth.
"""

from datetime import datetime
import logging
import os
from pathlib import Path
import sys

# Configure logging format
LOG_FORMAT = "%(asctime)s.%(msecs)03d | %(levelname)-7s | %(name)s - %(message)s"
LOG_DATE_FORMAT = "%H:%M:%S"

# Get log level from environment or default to INFO
LOG_LEVEL = os.environ.get("HIREEX_LOG_LEVEL", "INFO").upper()
NUMERIC_LEVEL = getattr(logging, LOG_LEVEL, logging.INFO)

# Create logger
logger = logging.getLogger("hireex")
logger.setLevel(NUMERIC_LEVEL)

# Create console handler
console_handler = logging.StreamHandler(sys.stdout)
console_handler.setLevel(NUMERIC_LEVEL)

# Create formatter
formatter = logging.Formatter(LOG_FORMAT, LOG_DATE_FORMAT)
console_handler.setFormatter(formatter)

# Add handler to logger
logger.addHandler(console_handler)

# Optional file handler for persistent logs
LOG_TO_FILE = os.environ.get("HIREEX_LOG_TO_FILE", "0") == "1"
if LOG_TO_FILE:
    log_dir = Path("logs")
    log_dir.mkdir(exist_ok=True)
    log_file = log_dir / f"hireex_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log"
    file_handler = logging.FileHandler(log_file)
    file_handler.setLevel(NUMERIC_LEVEL)
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)
    logger.info(f"Logging to file: {log_file}")

# Prevent propagation to root logger to avoid duplicate logs
logger.propagate = False

logger.debug("Logger initialized")
