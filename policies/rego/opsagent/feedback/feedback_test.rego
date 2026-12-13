package opsagent.feedback_test

import rego.v1

import data.opsagent.feedback

ca := "/subscriptions/s/resourceGroups/rg-pilot-dev/providers/Microsoft.App/containerApps/ca-pilot-dev"

kv := "/subscriptions/s/resourceGroups/rg-pilot-dev/providers/Microsoft.KeyVault/vaults/kv-pilot-dev"

scan(env, changes) := {"workload": "pilot", "environment": env, "changes": changes, "policy_states": []}

modify(id, props) := {"changeType": "Modify", "resourceId": id, "properties": props}

test_modified_property_is_drift if {
	fs := feedback.findings with input as scan("dev", [modify(ca, ["properties.template.scale.maxReplicas"])])
	some f in fs
	f.class == "modified"
	f.resource_type == "microsoft.app/containerapps"
	f.properties == ["properties.template.scale.maxReplicas"]
	f.auto_fix
}

test_noise_only_modify_is_not_a_finding if {
	fs := feedback.findings with input as scan("dev", [modify(ca, ["properties.provisioningState"])])
	count(fs) == 0
}

test_noise_is_dropped_from_a_real_change if {
	fs := feedback.findings with input as scan("dev", [modify(ca, ["properties.provisioningState", "tags.owner"])])
	some f in fs
	f.properties == ["tags.owner"]
}

test_unchanged_and_unmanaged_are_quiet if {
	fs := feedback.findings with input as scan("dev", [
		{"changeType": "NoChange", "resourceId": ca, "properties": []},
		{"changeType": "Ignore", "resourceId": kv, "properties": []},
	])
	count(fs) == 0
}

test_missing_resource_is_drift if {
	fs := feedback.findings with input as scan("test", [{"changeType": "Create", "resourceId": kv, "properties": []}])
	some f in fs
	f.class == "missing"
	f.resource_type == "microsoft.keyvault/vaults"
	f.auto_fix
}

test_unsupported_is_unknown_and_never_auto_fixed if {
	fs := feedback.findings with input as scan("dev", [{"changeType": "Unsupported", "resourceId": kv, "properties": []}])
	some f in fs
	f.class == "unknown"
	not f.auto_fix
}

test_prd_findings_wait_for_a_person if {
	fs := feedback.findings with input as scan("prd", [modify(ca, ["properties.template.scale.maxReplicas"])])
	some f in fs
	f.class == "modified"
	not f.auto_fix
}

test_noncompliant_policy_state_is_a_finding if {
	fs := feedback.findings with input as {
		"workload": "pilot", "environment": "dev", "changes": [],
		"policy_states": [
			{"complianceState": "NonCompliant", "resourceId": kv, "resourceType": "Microsoft.KeyVault/vaults", "policyAssignmentName": "a1", "policyDefinitionName": "d1", "policyDefinitionAction": "audit"},
			{"complianceState": "Compliant", "resourceId": ca, "resourceType": "Microsoft.App/containerApps", "policyAssignmentName": "a1", "policyDefinitionName": "d1"},
		],
	}
	count(fs) == 1
	some f in fs
	f.kind == "compliance"
	f.policy.definition == "d1"
	f.auto_fix
}

test_child_type_noise_from_config if {
	db := "/subscriptions/s/resourceGroups/rg-pilot-dev/providers/Microsoft.DBforPostgreSQL/flexibleServers/psql/databases/app"
	fs := feedback.findings with input as scan("dev", [{"changeType": "Modify", "resourceId": db, "resourceType": "Microsoft.DBforPostgreSQL/flexibleServers/databases", "properties": ["properties"]}])
	count(fs) == 0
}

test_env_values_from_reference_are_noise if {
	fs := feedback.findings with input as scan("dev", [modify(ca, ["properties.template.containers.0.env.1.value", "properties.template.scale.maxReplicas"])])
	some f in fs
	f.properties == ["properties.template.scale.maxReplicas"]
}

test_security_property_drift_is_flagged if {
	fs := feedback.findings with input as scan("dev", [modify(kv, ["properties.enableRbacAuthorization"])])
	some f in fs
	f.class == "modified"
	f.security
	f.auto_fix
}

test_ingress_allow_insecure_is_flagged if {
	fs := feedback.findings with input as scan("dev", [modify(ca, ["properties.configuration.ingress.allowInsecure"])])
	some f in fs
	f.security
}

test_scale_drift_is_not_security if {
	fs := feedback.findings with input as scan("dev", [modify(ca, ["properties.template.scale.maxReplicas"])])
	some f in fs
	not f.security
}

test_security_flag_needs_matching_type if {
	# allowInsecure is listed for container apps only
	fs := feedback.findings with input as scan("dev", [modify(kv, ["properties.configuration.ingress.allowInsecure"])])
	some f in fs
	not f.security
}

test_whole_network_acls_change_is_security if {
	fs := feedback.findings with input as scan("dev", [modify(kv, ["properties.networkAcls"])])
	some f in fs
	f.security
}

# M7: health model entities carry live state that is never drift; their signals stay checked.
test_health_entity_state_is_noise if {
	ent := "/subscriptions/s/resourceGroups/rg-pilot-dev/providers/Microsoft.CloudHealth/healthmodels/hm-pilot-dev/entities/api"
	fs := feedback.findings with input as scan("dev", [{"changeType": "Modify", "resourceId": ent, "resourceType": "Microsoft.CloudHealth/healthmodels/entities", "properties": [
		"properties.healthState",
		"properties.signalGroups.azureResource.resourceHealth.signalName",
		"properties.signalGroups.azureResource.resourceHealth.status",
		"properties.signalGroups.azureResource.signals.0.status",
		"properties.signalGroups.azureResource.signals.1.evaluationRules.unhealthyRule.threshold",
	]}])
	some f in fs
	f.properties == ["properties.signalGroups.azureResource.signals.1.evaluationRules.unhealthyRule.threshold"]
}
