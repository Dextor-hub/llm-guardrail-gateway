FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY gateway ./gateway
COPY teams.example.json .
EXPOSE 8060
CMD ["uvicorn", "gateway.main:app", "--host", "0.0.0.0", "--port", "8060"]
