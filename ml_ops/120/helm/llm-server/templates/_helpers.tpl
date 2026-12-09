{{- define "llm-server.secretName" -}}
{{- if .Values.existingSecret }}{{ .Values.existingSecret }}{{ else }}{{ .Release.Name }}-jwt{{ end -}}
{{- end -}}
