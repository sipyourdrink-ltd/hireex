"""
Initialize the database with tables and initial data.
"""

import asyncio
import logging

from rich.console import Console
from rich.panel import Panel
import typer

from core.db.engine import create_db_and_tables

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)
console = Console()

app = typer.Typer()


@app.command()
def init_db(
    create_tables: bool = typer.Option(
        True,
        "--create-tables/--no-create-tables",
        help="Create database tables",
    ),
) -> None:
    """Initialize the database with tables and initial data.

    Note: ticket 210 removed DB-backed API-key management. A single
    ``OPENROUTER_API_KEY`` in the environment is expected instead.
    """
    console.print(
        Panel.fit(
            "Initializing HireEx database",
            title="HireEx",
            border_style="blue",
        ),
    )

    if create_tables:
        console.print("Creating database tables...", style="yellow")
        asyncio.run(_create_tables())
        console.print("✅ Database tables created successfully", style="green")

    console.print(
        Panel.fit(
            "Database initialization complete",
            title="HireEx",
            border_style="green",
        ),
    )


async def _create_tables() -> bool | None:
    """Create database tables."""
    try:
        await create_db_and_tables()
        return True
    except Exception as e:
        logger.exception(f"Error creating tables: {e}")
        console.print(f"❌ Error creating tables: {e}", style="red")
        return False


if __name__ == "__main__":
    app()
