using 'main.bicep'

param location = readEnvironmentVariable('OPSAGENT_LOCATION', 'canadacentral')
param allowedLocations = ['canadacentral']
param enforceRequiredTags = false
// Visual Studio Professional credit is 50 a month with a spending limit.
param subscriptionBudget = int(readEnvironmentVariable('OPSAGENT_SUBSCRIPTION_BUDGET', '50'))
param sandboxBudget = int(readEnvironmentVariable('OPSAGENT_SANDBOX_BUDGET', '10'))
param budgetContactEmails = split(readEnvironmentVariable('OPSAGENT_BUDGET_EMAILS', 'owner@example.com'), ',')
param budgetStartDate = readEnvironmentVariable('OPSAGENT_BUDGET_START', '2026-12-01')
