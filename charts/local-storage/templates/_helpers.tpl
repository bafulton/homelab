{{- /*
The storage class shared by a backup's static cache PersistentVolume and the
cache claim VolSync creates for it. No StorageClass object exists: the claim
binds to the volume by class and claimRef alone.
*/ -}}
{{- define "local-storage.cacheClass" -}}
local-storage-volsync-cache
{{- end }}
