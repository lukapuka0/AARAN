import re

# Read the file
with open('run_tests.py', 'r') as f:
    content = f.read()

# Replace all occurrences of RestrictedSTEvaluator with RestrictedASTEvaluator
content = content.replace('RestrictedSTEvaluator', 'RestrictedASTEvaluator')

# Write back
with open('run_tests.py', 'w') as f:
    f.write(content)

print("Fixed all typos in run_tests.py")
