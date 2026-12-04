# 에이전트 서비스 실행 환경
# 1) 시작 이미지와 Python 버전을 고정한다.
FROM python:3.13-slim-bookworm

# 2) 사진 글자 읽기에 쓰는 tesseract 와 한국어 데이터를 설치하고, 패키지 목록 캐시를 지운다.
RUN apt-get update \
    && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-kor \
    && rm -rf /var/lib/apt/lists/*

# 3) 작업 폴더를 정한다.
WORKDIR /app

# 4) requirements.txt 만 먼저 복사해 설치한다. 코드만 바뀐 빌드에서는 이 단계를 캐시로 다시 쓴다.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# 5) 코드를 복사한다. 넣지 않을 파일은 .dockerignore 에 적는다.
COPY . .

# 6) 관리자(root)가 아닌 사용자로 실행한다.
RUN useradd --create-home appuser
USER appuser

# 7) PORT 환경변수의 포트로 실행한다(없으면 8080).
#    exec 로 sh 를 uvicorn 으로 바꿔, Ctrl+C 와 종료 신호를 uvicorn 이 직접 받게 한다.
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8080}"]
