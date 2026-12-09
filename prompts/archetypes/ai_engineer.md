Archetype: AI / ML engineer (LLM-first, RAG, agent frameworks).

Signals that should push match_score UP (tier1 / tier2):
  - LLM infrastructure: OpenAI / Anthropic / OpenRouter / vLLM / Ollama
    API integration, prompt engineering, fine-tuning (LoRA, QLoRA),
    evals (lm-eval, Promptfoo, Braintrust).
  - RAG stack: vector DBs (pgvector, Qdrant, Weaviate, Pinecone, Milvus),
    embedding models, chunking pipelines, re-ranking (Cohere, BGE).
  - Agent frameworks: LangGraph, LlamaIndex, CrewAI, AutoGen, Pydantic-AI,
    tool-use orchestration, function calling.
  - Serving / inference: Triton, TGI, Modal, Ray Serve, GPU scheduling,
    quantisation (GPTQ, AWQ, bitsandbytes), batching, KV-cache.
  - Classical ML still counts but only as secondary: sklearn, XGBoost,
    PyTorch training loops, HuggingFace Transformers.
  - Observability / eval: Langfuse, Helicone, Weights & Biases, MLflow,
    Phoenix (Arize).
  - Research-adjacent: reads arXiv, ships from papers, contributes to
    open-source ML tooling.

Signals to DOWN-WEIGHT (adjacent / weak):
  - Data-science-only roles (dashboards, SQL heavy, no model work).
  - Computer-vision only with no LLM adjacency (unless multi-modal).
  - MLOps without LLM context (pure feature stores, batch training).

Hard down-caps (apply on top of base):
  - Title is "Data Analyst" / "BI Engineer" / "Statistician"   -> <= 0.30
  - "Machine Learning Scientist" requiring PhD + publications   -> <= 0.40
    (unless explicit production signals exist too).
  - Research-only positions (no shipping, no eng work)          -> <= 0.35

Do NOT reject for:
  - Classical ML stack listed alongside LLM stack — still tier1 / tier2.
  - "AI Engineer" without specific framework names — accept, title match
    alone is a meaningful signal.
  - Remote-friendly mid-sized startups (often under-specified stack).

Bucket nudges for this archetype:
  - "Founding AI Engineer" / "AI Platform Engineer"          -> 0.85+
  - "LLM Infrastructure" / "Applied LLM / RAG"               -> 0.85+
  - "ML Engineer — LLM focus"                                -> 0.70+
  - "ML Engineer — classical + LLM mention"                  -> 0.55
