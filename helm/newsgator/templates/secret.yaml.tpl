apiVersion: v1
kind: Secret
metadata:
  name: {{ include "newsgator.fullname" . }}
  labels:
    {{- include "newsgator.labels" . | nindent 4 }}
type: Opaque
data:
  {{- $existing := lookup "v1" "Secret" .Release.Namespace (include "newsgator.fullname" .) }}
  {{- $secretKey := .Values.config.secretKey }}
  {{- if not $secretKey }}
    {{- if and $existing $existing.data (index $existing.data "SECRET_KEY") }}
      {{- $secretKey = index $existing.data "SECRET_KEY" | b64dec }}
    {{- else }}
      {{- $secretKey = randAlphaNum 64 }}
    {{- end }}
  {{- end }}
  DATABASE_URL: {{ required "config.databaseUrl must not be empty" .Values.config.databaseUrl | b64enc | quote }}
  SECRET_KEY: {{ $secretKey | b64enc | quote }}
  LLM_API_KEY: {{ .Values.config.llm.apiKey | default "not-needed" | b64enc | quote }}
  {{- with .Values.config.vectorStore.qdrant.apiKey }}
  QDRANT_API_KEY: {{ . | b64enc | quote }}
  {{- end }}
  {{- with .Values.config.readeck.token }}
  READECK_TOKEN: {{ . | b64enc | quote }}
  {{- end }}
