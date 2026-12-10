FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY worker.py mcp_server.py ./
ENV PYTHONUNBUFFERED=1 UPLOAD_DIR=/data/uploads
RUN mkdir -p /data/uploads
EXPOSE 8000
# The same image runs the API (default), the RAG worker (python worker.py), the MCP
# server (python mcp_server.py) and the sample-docs loader (python -m app.rag.seed_docs /docs).
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
