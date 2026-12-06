package finops.budget_test

import rego.v1

import data.finops.budget

test_stop_when_projection_above_budget if {
	budget.decision == "stop" with input as {"projected_cost": 0.30, "budget": 0.28}
}

test_keep_when_projection_below_budget if {
	budget.decision == "keep" with input as {"projected_cost": 0.25, "budget": 0.28}
}

test_keep_when_projection_equals_budget if {
	budget.decision == "keep" with input as {"projected_cost": 0.28, "budget": 0.28}
}

test_deny_message_only_when_stopping if {
	count(budget.deny) == 0 with input as {"projected_cost": 0.25, "budget": 0.28}
	count(budget.deny) == 1 with input as {"projected_cost": 0.30, "budget": 0.28}
}

test_batch_decisions if {
	d := budget.decisions with input as {"cases": [
		{"id": "a", "projected_cost": 0.30, "budget": 0.28},
		{"id": "b", "projected_cost": 0.20, "budget": 0.28},
	]}
	d.a == "stop"
	d.b == "keep"
}
