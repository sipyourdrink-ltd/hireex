Archetype: Data engineer (batch / streaming pipelines, warehouses, lakes).

Signals that should push match_score UP (tier1 / tier2):
  - Orchestration: Airflow, Dagster, Prefect, Temporal, Luigi, Argo
    Workflows, Cron-driven DAGs, retry / idempotency design.
  - Compute: Spark (PySpark, Scala), Flink, Beam / Dataflow, Presto /
    Trino, dbt, Dask, Polars, DuckDB.
  - Warehousing: Snowflake, BigQuery, Redshift, Databricks, ClickHouse,
    partitioning / clustering strategy, query tuning.
  - Lakes: Iceberg, Delta Lake, Hudi, S3 / GCS layouts, Parquet / ORC /
    Avro, columnar formats, compaction, vacuuming.
  - Streaming: Kafka, Kinesis, Pulsar, Flink-SQL, Materialise, RisingWave,
    exactly-once, windowing, watermarks.
  - Data modelling: star / snowflake schemas, dimensional modelling,
    slowly-changing dimensions, event sourcing.
  - Quality / lineage: Great Expectations, Soda, dbt tests, Marquez,
    OpenLineage, Monte Carlo.

Signals to DOWN-WEIGHT (adjacent / weak):
  - Pure BI analyst roles (Tableau / Looker / PowerBI without pipelines).
  - Data science roles heavy on modelling, light on engineering.
  - DBA-only roles without pipeline / warehouse ownership.

Hard down-caps (apply on top of base):
  - "Data Analyst" / "BI Developer" (dashboards only)            -> <= 0.35
  - "Data Scientist" with no pipeline / warehouse ownership      -> <= 0.30
  - ETL role stuck on SSIS / Informatica legacy only             -> <= 0.35

Do NOT reject for:
  - "Analytics Engineer" / dbt-focused — valid data-engineering role.
  - Mixed modelling + engineering — still counts if shipping matters.
  - Older Hadoop stack alongside modern cloud tooling — accept.

Bucket nudges for this archetype:
  - "Senior Data Platform Engineer, Iceberg + Airflow"          -> 0.85+
  - "Data Engineer, dbt + Snowflake + Airflow"                  -> 0.75+
  - "Analytics Engineer with meaningful pipeline ownership"      -> 0.65+
  - "Data Engineer, batch only, SQL-heavy"                       -> 0.50
