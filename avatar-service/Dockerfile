# syntax=docker/dockerfile:1.7
# Isolated CUDA image. Model weights remain runtime volumes under /models.
FROM nvidia/cuda:12.4.1-cudnn-devel-ubuntu22.04

ARG DEBIAN_FRONTEND=noninteractive
ARG LONGCAT_GIT_REF=6b3f4b8582a8bc3f20f795735f5383716c4ba794

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    AVATAR_SERVICE_DATA_DIR=/data \
    AVATAR_SERVICE_LONGCAT_REPO_DIR=/opt/LongCat-Video \
    AVATAR_SERVICE_LONGCAT_WEIGHTS_DIR=/models/LongCat-Video-Avatar-1.5

RUN apt-get update \
    && apt-get install --no-install-recommends -y \
        ca-certificates ffmpeg git ninja-build python3.10 python3.10-dev python3-pip tini \
    && rm -rf /var/lib/apt/lists/* \
    && ln -sf /usr/bin/python3.10 /usr/local/bin/python

# Versions follow the official Avatar 1.5 quick start. The checkout is immutable.
RUN python -m pip install --no-cache-dir --upgrade pip setuptools wheel \
    && python -m pip install --no-cache-dir \
        torch==2.6.0+cu124 torchvision==0.21.0+cu124 torchaudio==2.6.0+cu124 \
        --index-url https://download.pytorch.org/whl/cu124 \
    && git clone --filter=blob:none https://github.com/meituan-longcat/LongCat-Video.git /opt/LongCat-Video \
    && git -C /opt/LongCat-Video checkout "${LONGCAT_GIT_REF}" \
    && python -m pip install --no-cache-dir ninja psutil packaging \
    && python -m pip install --no-cache-dir --no-build-isolation flash_attn==2.7.4.post1 \
    && python -m pip install --no-cache-dir \
        -r /opt/LongCat-Video/requirements.txt \
        -r /opt/LongCat-Video/requirements_avatar.txt

WORKDIR /service
COPY . /service
RUN python -m pip install --no-cache-dir -r requirements.lock \
    && python -m pip install --no-cache-dir --no-deps . \
    && groupadd --gid 10001 avatar \
    && useradd --uid 10001 --gid avatar --create-home avatar \
    && install -d -o avatar -g avatar -m 0700 /data /models

USER avatar
EXPOSE 8010

HEALTHCHECK --interval=30s --timeout=5s --start-period=120s --retries=3 \
  CMD python -c "import os,urllib.request; r=urllib.request.Request('http://127.0.0.1:8010/health',headers={'Authorization':'Bearer '+os.environ['AVATAR_SERVICE_API_KEY']}); urllib.request.urlopen(r,timeout=3).read()"

ENTRYPOINT ["tini", "--"]
CMD ["uvicorn", "avatar_service.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8010", "--no-proxy-headers"]
