#!/usr/bin/env python3
import sys

# Check syntax of calculator.py without running it
try:
    with open('calculator.py', 'r') as f:
        code = f.read()
    compile(code, 'calculator.py', 'exec')
    print('Syntax check passed!')
except SyntaxError as e:
    print(f'Syntax error at line {e.lineno}: {e.msg}')
    sys.exit(1)
