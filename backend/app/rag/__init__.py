"""RAG app (retrieval-augmented generation): company documents in, cited passages out.

Ingestion (API upload -> Kafka -> worker.py):
    documents.py  validate + store an upload, insert its row, publish a Kafka event
    kafka_bus.py  Kafka producer/consumer for the "document-uploaded" topic
    ingest.py     worker side: parse -> chunk -> embed -> save to pgvector
    parsing.py    PDF / Markdown / text -> ordered text units with page and section
    chunking.py   text units -> ~900-character chunks that stay inside one section
    seed_docs.py  one-shot loader for the sample files in docs/

Retrieval (agent tool search_documents):
    retrieval.py  embeddings + hybrid search (vector similarity + keyword), fused by RRF

Never touches the HR tables, and the text_to_sql app never touches documents.
"""
