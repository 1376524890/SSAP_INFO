ARG DIFY_IMAGE
FROM ${DIFY_IMAGE}
USER root
ARG COMPONENT
COPY patch_runtime.py /opt/ssap/patch_runtime.py
RUN python /opt/ssap/patch_runtime.py "${COMPONENT}"
USER dify
