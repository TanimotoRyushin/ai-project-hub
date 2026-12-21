"""Schema v1 tab names and ordered columns."""

META = ("id", "created_at", "updated_at", "version", "content_hash")

SYSTEM_TABS = {
    "Users": META + ('firebase_uid', 'username', 'display_name', 'mcp_identities', 'active'),
    "Workspaces": META + ('name', 'icon', 'theme_color', 'timezone', 'management_sheet_id', 'drive_folder_id', 'instructions', 'enabled', 'provisioning'),
    "Memberships": META + ('workspace_id', 'user_id', 'role', 'active'),
    "StorageConnections": META + ('workspace_id', 'user_id', 'google_sub', 'account_label', 'credential_ref', 'scopes', 'status', 'authorized_at'),
    "SystemSettings": META + ('key', 'value'),
    "SchemaVersions": META + ('scope', 'workspace_id', 'schema_version', 'status', 'operation_id', 'checksum', 'applied_at'),
    "SystemLogs": META + ('operation_id', 'actor_id', 'workspace_id', 'event', 'state', 'payload_hash', 'result'),
}

WORKSPACE_TABS = {
    "Projects": META + ('name', 'summary', 'background', 'purpose', 'goals', 'tech_stack', 'status', 'start_date', 'target_end_date', 'instructions', 'folder_id', 'overview_doc_id', 'instructions_doc_id', 'assets_folder_id', 'documents_folder_id', 'projected_version', 'projection_status', 'archived_at'),
    "Tasks": META + ('title', 'description', 'project_id', 'parent_id', 'status_key', 'priority_key', 'due_date', 'estimate_minutes', 'completed_at', 'archived_at', 'recurring_id', 'occurrence_date', 'import_key'),
    "TaskDependencies": META + ('prerequisite_id', 'successor_id', 'archived_at'),
    "Tags": META + ('name', 'color', 'archived_at'),
    "TaskTags": META + ('task_id', 'tag_id', 'archived_at'),
    "CustomFields": META + ('name', 'type', 'options', 'required', 'archived_at'),
    "CustomValues": META + ('task_id', 'field_id', 'value', 'archived_at'),
    "RecurringTasks": META + ('name', 'template', 'unit', 'interval', 'weekdays', 'anchor_date', 'end_date', 'enabled', 'last_evaluated_date'),
    "TimeEntries": META + ('task_id', 'user_id', 'work_date', 'minutes', 'description', 'archived_at'),
    "Reports": META + ('kind', 'start_date', 'end_date', 'project_id', 'author_id', 'title', 'body', 'context', 'generated_at', 'archived_at'),
    "Assets": META + ('drive_file_id', 'project_id', 'label', 'source', 'mime_type', 'last_known_revision', 'availability', 'archived_at'),
    "Decisions": META + ('project_id', 'title', 'background', 'decision', 'rationale', 'alternatives', 'impact', 'status', 'supersedes_id', 'author_id'),
    "Handoffs": META + ('project_id', 'summary', 'completed', 'in_progress', 'unresolved', 'next_actions', 'task_ids', 'asset_ids', 'decision_ids', 'source', 'author_id'),
    "ExternalLinks": META + ('project_id', 'title', 'url', 'archived_at'),
    "ActivityLogs": META + ('operation_id', 'actor_id', 'source', 'entity_type', 'entity_id', 'project_id', 'action', 'before', 'after', 'request_hash', 'result_refs'),
    "Settings": META + ('key', 'value'),
    "SyncConflicts": META + ('operation_id', 'entity_type', 'entity_id', 'observed_at', 'reason', 'baseline', 'current', 'status', 'resolution', 'resolved_by', 'resolved_at'),
}


# Optional extension. Keep the v1 checksum stable for existing system books.
AUTH_TABS = {"PasswordCredentials": META + ("user_id", "password_hash")}
