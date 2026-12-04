FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /srv
RUN pip install anthropic
COPY app.py ./
EXPOSE 8000
CMD ["python", "app.py"]
