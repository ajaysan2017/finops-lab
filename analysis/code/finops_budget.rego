package finops.budget

import rego.v1

# One budget guardrail used by BOTH arms of the comparison.
# The only difference between the arms is what is passed in as "projected_cost":
#   static arm      -> the pre-deployment estimate of the week's usage cost
#   predictive arm  -> the forecast of the week's usage cost made after one week of observed usage
# A case is stopped when its projected cost is above its budget, otherwise it is kept.

decision_for(c) := "stop" if c.projected_cost > c.budget

decision_for(c) := "keep" if c.projected_cost <= c.budget

# A map from case id to the decision, for a batch of cases passed as input.cases
decisions[id] := decision_for(c) if {
	some c in input.cases
	id := c.id
}

# Single-case form, handy for unit tests and for Conftest-style checks
decision := decision_for(input)

deny contains msg if {
	decision == "stop"
	msg := sprintf("projected usage cost %.4f is above the budget %.4f", [input.projected_cost, input.budget])
}
