{{- define "swarmforge.labels" -}}
app.kubernetes.io/part-of: swarmforge
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ .Chart.Name }}-{{ .Chart.Version }}
{{- end -}}

{{- define "swarmforge.selector" -}}
app.kubernetes.io/name: {{ . }}
app.kubernetes.io/part-of: swarmforge
{{- end -}}

{{- define "swarmforge.dbHost" -}}
{{- if .Values.database.bundled -}}postgres{{- else -}}{{ required "database.host is required when database.bundled is false" .Values.database.host }}{{- end -}}
{{- end -}}

{{- define "swarmforge.authURL" -}}
https://{{ .Values.hosts.auth }}{{ if ne (int .Values.hosts.httpsPort) 443 }}:{{ .Values.hosts.httpsPort }}{{ end }}
{{- end -}}

{{/* Restricted pod/container security settings (Phase 5 hardening). */}}
{{- define "swarmforge.podSecurity" -}}
runAsNonRoot: true
runAsUser: 10001
runAsGroup: 10001
fsGroup: 10001
seccompProfile:
  type: RuntimeDefault
{{- end -}}

{{- define "swarmforge.containerSecurity" -}}
allowPrivilegeEscalation: false
readOnlyRootFilesystem: true
capabilities:
  drop: ["ALL"]
{{- end -}}

{{/* Postgres connection settings for psql-based helpers. */}}
{{- define "swarmforge.pgEnv" -}}
- name: PGHOST
  value: {{ include "swarmforge.dbHost" . | quote }}
- name: PGPORT
  value: {{ .Values.database.port | quote }}
- name: PGUSER
  value: {{ .Values.database.user | quote }}
- name: PGPASSWORD
  valueFrom:
    secretKeyRef:
      name: {{ .Values.secrets.existingSecret }}
      key: db-password
- name: PGSSLMODE
  value: {{ .Values.database.sslmode | quote }}
{{- end -}}

{{/* An init container that creates the given databases if missing. */}}
{{- define "swarmforge.dbInit" -}}
- name: db-init
  image: {{ .root.Values.images.postgres }}
  imagePullPolicy: IfNotPresent
  command: ["/bin/sh", "/scripts/db-init.sh"]
  env:
    {{- include "swarmforge.pgEnv" .root | nindent 4 }}
    - name: SWARMFORGE_DATABASES
      value: {{ .databases | quote }}
  securityContext:
    allowPrivilegeEscalation: false
    capabilities:
      drop: ["ALL"]
  volumeMounts:
    - name: db-init
      mountPath: /scripts
{{- end -}}

{{- define "swarmforge.dbInitVolume" -}}
- name: db-init
  configMap:
    name: swarmforge-db-init
{{- end -}}
