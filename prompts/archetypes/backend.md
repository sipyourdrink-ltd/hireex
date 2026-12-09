Archetype: Backend / API engineer (services, databases, distributed systems).

Signals that should push match_score UP (tier1 / tier2):
  - Languages: Python (FastAPI, Django, Flask), Go, Rust, Java (Spring),
    Kotlin, Node (NestJS, Fastify), Elixir (Phoenix), Ruby (Rails).
  - Databases: Postgres, MySQL, SQLite, CockroachDB, Cassandra, ScyllaDB,
    DynamoDB, MongoDB, Redis, Elasticsearch, OpenSearch, ClickHouse.
  - Messaging / streaming: Kafka, NATS, RabbitMQ, Pulsar, SQS, Kinesis,
    gRPC, REST, GraphQL, event-driven architectures.
  - Caching & search: Redis (as cache/queue), Memcached, Elasticsearch /
    OpenSearch, query-side caching, CDN / edge compute.
  - Distributed systems: consensus (Raft, Paxos), sharding, replication,
    leader election, idempotency, exactly-once semantics.
  - Scaling story: high-throughput APIs, billions of requests, latency
    SLAs, queue-driven async processing.
  - API design: OpenAPI / Swagger, Protobuf, gRPC, versioning, pagination,
    rate limiting, auth (OAuth2, JWT, mTLS).

Signals to DOWN-WEIGHT (adjacent / weak):
  - Full-stack roles where 70 %+ is React / Next.js work.
  - CRUD-only roles at small agencies — no scaling signal.
  - WordPress / Drupal / Shopify backend roles.

Hard down-caps (apply on top of base):
  - "Senior Full Stack" requiring ≥ 50 % frontend (CSS / UX polish)  -> <= 0.40
  - PHP-monolith maintenance roles (Laravel / Symfony legacy)        -> <= 0.35
  - "Backend" that is really DBA-only (stored procs, no services)    -> <= 0.30

Do NOT reject for:
  - Mix of languages (Python + Go is extremely common).
  - Microservices AND monoliths in the same stack — realistic.
  - "Backend-leaning full-stack" — accept if backend is clearly primary.

Bucket nudges for this archetype:
  - "Staff Backend Engineer, distributed systems"           -> 0.85+
  - "Senior Backend, Python + Postgres + Kafka"             -> 0.80+
  - "Backend Engineer at infra-heavy startup"               -> 0.70+
  - "Full-stack with strong backend bias"                   -> 0.55
