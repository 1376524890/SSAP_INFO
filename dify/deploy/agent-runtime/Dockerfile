ARG DIFY_IMAGE
FROM ${DIFY_IMAGE}
USER root
ARG COMPONENT
ARG SSAP_RUNTIME_REVISION=manual
LABEL club.cyberpioneer.ssap.runtime=$SSAP_RUNTIME_REVISION
COPY patch_runtime.py /opt/ssap/patch_runtime.py
RUN python /opt/ssap/patch_runtime.py "${COMPONENT}"
USER dify
