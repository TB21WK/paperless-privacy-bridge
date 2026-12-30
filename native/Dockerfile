FROM paperlessngx/paperless-ngx@sha256:d704e84f88300eb6ab001ab15720a2330ff99169cf9f94d6b8fcc44b63a84c84
USER root
COPY apply_patch.py /tmp/privacy-apply.py
RUN python /tmp/privacy-apply.py && rm /tmp/privacy-apply.py
COPY privacy_bridge_native.py /usr/src/paperless/src/privacy_bridge_native.py
COPY native.js native.css /usr/src/paperless/src/privacy_bridge_assets/
LABEL privacy-bridge.native.version="0.5.2" privacy-bridge.paperless.version="3.4.2"
