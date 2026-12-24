FROM python:3.13-slim
RUN pip install --no-cache-dir 'trustme>=1.2,<2' && mkdir /trust && chown 12001 /trust
COPY fixtures.py /fixtures.py
USER 12001
CMD ["python", "-B", "/fixtures.py"]
