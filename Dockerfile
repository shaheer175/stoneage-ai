FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml README.md ./
COPY stoneage_ai ./stoneage_ai
RUN pip install --no-cache-dir . && useradd -m stoneage && mkdir /data && chown stoneage /data
USER stoneage
ENV STONEAGE_DATA_DIR=/data
VOLUME ["/data"]
EXPOSE 8000
CMD ["uvicorn", "stoneage_ai.app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
