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

{{/* The same for an image that runs as another user: (dict "uid" N "gid" N). */}}
{{- define "swarmforge.podSecurityAs" -}}
runAsNonRoot: true
runAsUser: {{ .uid }}
runAsGroup: {{ .gid }}
fsGroup: {{ .gid }}
fsGroupChangePolicy: OnRootMismatch
seccompProfile:
  type: RuntimeDefault
{{- end -}}

{{/* Where the API and the worker send traces, metrics and logs. */}}
{{- define "swarmforge.telemetryEnv" -}}
{{- if .Values.observability.enabled }}
- name: OTEL_EXPORTER_OTLP_TRACES_ENDPOINT
  value: http://tempo:4318/v1/traces
- name: OTEL_EXPORTER_OTLP_METRICS_ENDPOINT
  value: http://prometheus:9090/api/v1/otlp/v1/metrics
- name: OTEL_METRIC_EXPORT_INTERVAL
  value: "15000"
- name: SWARMFORGE_LOKI_URL
  value: http://loki:3100
{{- end }}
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
  # psql only reads: run it as the image's postgres user (999), read-only.
  securityContext:
    runAsNonRoot: true
    runAsUser: 999
    runAsGroup: 999
    seccompProfile:
      type: RuntimeDefault
    {{- include "swarmforge.containerSecurity" . | nindent 4 }}
  resources:
    requests: {cpu: 10m, memory: 32Mi}
    limits: {memory: 128Mi}
  volumeMounts:
    - name: db-init
      mountPath: /scripts
{{- end -}}

{{- define "swarmforge.dbInitVolume" -}}
- name: db-init
  configMap:
    name: swarmforge-db-init
{{- end -}}

{{/* Database settings for the Temporal server and its schema tool. */}}
{{- define "swarmforge.temporalDbEnv" -}}
- name: DB
  value: postgres12
- name: DB_PORT
  value: {{ .Values.database.port | quote }}
- name: POSTGRES_SEEDS
  value: {{ include "swarmforge.dbHost" . | quote }}
- name: POSTGRES_USER
  value: {{ .Values.database.user | quote }}
- name: POSTGRES_PWD
  valueFrom:
    secretKeyRef:
      name: {{ .Values.secrets.existingSecret }}
      key: db-password
- name: SQL_PASSWORD
  valueFrom:
    secretKeyRef:
      name: {{ .Values.secrets.existingSecret }}
      key: db-password
- name: POSTGRES_TLS_ENABLED
  value: {{ ne .Values.database.sslmode "disable" | quote }}
- name: DBNAME
  value: temporal
- name: VISIBILITY_DBNAME
  value: temporal_visibility
{{- end -}}

{{/* A StatefulSet volume claim for the monitoring services. */}}
{{- define "swarmforge.obsClaim" -}}
- metadata:
    name: data
  spec:
    accessModes: ["ReadWriteOnce"]
    {{- with .root.Values.observability.storageClass }}
    storageClassName: {{ . }}
    {{- end }}
    resources:
      requests:
        storage: {{ .size }}
{{- end -}}

{{/* How the API hands out member invitations (api.memberInvites). */}}
{{- define "swarmforge.memberInvites" -}}
{{- if .Values.api.memberInvites -}}{{ .Values.api.memberInvites }}{{- else if .Values.email.configure -}}email{{- else -}}link{{- end -}}
{{- end -}}

{{/* The public address of a hostname (adds the port when it isn't 443). */}}
{{- define "swarmforge.publicURL" -}}
https://{{ .host }}{{ if ne (int .root.Values.hosts.httpsPort) 443 }}:{{ .root.Values.hosts.httpsPort }}{{ end }}
{{- end -}}

{{/* "true" when Grafana signs in through Zitadel (sso). */}}
{{- define "swarmforge.ssoGrafana" -}}
{{- if and .Values.observability.enabled .Values.sso.enabled .Values.sso.grafanaClientId }}true{{ end -}}
{{- end -}}

{{/* "true" when the Temporal UI runs, behind the sign-in (sso). */}}
{{- define "swarmforge.ssoTemporal" -}}
{{- if and .Values.sso.enabled .Values.sso.temporalUi .Values.sso.temporalClientId }}true{{ end -}}
{{- end -}}

{{/* Every name the ingress answers for, space-separated (the internal
DNS zone gets a record for each one inside it). */}}
{{- define "swarmforge.publicHosts" -}}
{{- $hosts := list .Values.hosts.api .Values.hosts.auth -}}
{{- if .Values.observability.enabled -}}{{- $hosts = append $hosts .Values.hosts.grafana -}}{{- end -}}
{{- if include "swarmforge.ssoTemporal" . -}}{{- $hosts = append $hosts .Values.hosts.temporal -}}{{- end -}}
{{- if .Values.testIdp.enabled -}}{{- $hosts = append $hosts .Values.hosts.keycloak -}}{{- end -}}
{{- join " " $hosts -}}
{{- end -}}
