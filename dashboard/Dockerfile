FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
# 1. Tạo non-root user theo chuẩn bảo mật Production
RUN groupadd -r appuser && useradd -r -g appuser -m appuser
WORKDIR /app
# 2. Đóng gói mã nguồn vào trong Image (khác với Build Agent chỉ mount tạm)
COPY dashboard/ ./dashboard/
COPY tools/ ./tools/
COPY firmware/ ./firmware/
RUN mkdir -p /app/build /app/firmware/build \
    && chown -R appuser:appuser /app
USER appuser
EXPOSE 8000
# 3. Heo chết
HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/overview', timeout=3)" || exit 1
# 4. Bind 0.0.0.0 để trình duyệt Windows ngoài container truy cập được
CMD ["python", "dashboard/app.py", "--host", "0.0.0.0", "--port", "8000"]
