# Only the relay. The app runs on people's own computers.
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1
WORKDIR /srv
COPY relay/requirements.txt relay/
RUN pip install --no-cache-dir -r relay/requirements.txt
COPY relay relay
CMD ["python", "-m", "relay"]
