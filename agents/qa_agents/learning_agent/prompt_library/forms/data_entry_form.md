---
id: data_entry_form
version: 1
question: understand_page
applies_when: multi_field_form
priority: 8
---
Plan one normal flow first that gives every required field a realistic value suited to its type and hint, and ends with the submit button.
Then at most one negative flow, which leaves out one required field or gives one invalid value, says which in the goal, and expects shows_message.
Don't plan several flows that differ only in their values.
