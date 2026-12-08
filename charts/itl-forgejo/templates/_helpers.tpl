{{/*
Provenance labels for Jobs and CronJobs (and the jobTemplate of a CronJob).

Kubernetes does not copy a CronJob's labels onto the Jobs it creates, and Helm only sets
app.kubernetes.io/managed-by on its own release bookkeeping, not on the rendered workloads. The
Kyverno policy require-helm-provenance checks for managed-by: Helm on every Job/CronJob, so this
helper is included in the metadata of each of them (call it with the root context: `$`).
*/}}
{{- define "itl-forgejo.provenanceLabels" -}}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/part-of: itl-forgejo
{{- end -}}
