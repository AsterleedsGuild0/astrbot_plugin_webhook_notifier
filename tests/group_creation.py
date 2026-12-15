"""Registry-level equivalent of a completed private credential handoff."""


def delivered_group(registry, owner_platform_id, owner_user_id, name, target_group_id,
                    group_binding_mode="prebound_group"):
    draft, request_id, code, _ = registry.create_group_pending(
        owner_platform_id, owner_user_id, name, group_binding_mode, target_group_id
    )
    assert registry.record_group_delivery(draft)
    return draft, request_id, code
