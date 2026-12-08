#!/usr/bin/env python3
"""Run the calculator tests without GUI."""

import sys
sys.path.insert(0, '.')

from calculator import RestrictedASTEvaluator

print("\n" + "="*60)
print("Running AST-Based Arithmetic Evaluator Tests")
print("="*60 + "\n")

test_results = []

# Test 1: Basic addition
try:
    result = RestrictedASTEvaluator.parse_and_evaluate("3 + 4")
    assert result == 7, f"Expected 7, got {result}"
    print('Test 1a: Basic addition (3 + 4) = 7')
    test_results.append(("Addition", "PASS"))
except Exception as e:
    print(f'Test 1a: Addition failed - {e}')
    test_results.append(("Addition", f"FAIL: {e}"))

# Test 2: Basic subtraction
try:
    result = RestrictedASTEvaluator.parse_and_evaluate("10 - 3")
    assert result == 7, f"Expected 7, got {result}"
    print('Test 2a: Basic subtraction (10 - 3) = 7')
    test_results.append(("Subtraction", "PASS"))
except Exception as e:
    print(f'Test 2a: Subtraction failed - {e}')
    test_results.append(("Subtraction", f"FAIL: {e}"))

# Test 3: Basic multiplication
try:
    result = RestrictedASTEvaluator.parse_and_evaluate("6 * 7")
    assert result == 42, f"Expected 42, got {result}"
    print('Test 3a: Basic multiplication (6 * 7) = 42')
    test_results.append(("Multiplication", "PASS"))
except Exception as e:
    print(f'Test 3a: Multiplication failed - {e}')
    test_results.append(("Multiplication", f"FAIL: {e}"))

# Test 4: Basic division
try:
    result = RestrictedASTEvaluator.parse_and_evaluate("20 / 4")
    assert result == 5.0, f"Expected 5.0, got {result}"
    print('Test 4a: Basic division (20 / 4) = 5.0')
    test_results.append(("Division", "PASS"))
except Exception as e:
    print(f'Test 4a: Division failed - {e}')
    test_results.append(("Division", f"FAIL: {e}"))

# Test 5: Decimal numbers
try:
    result = RestrictedASTEvaluator.parse_and_evaluate("3.5 + 2.7")
    assert abs(result - 6.2) < 0.0001, f"Expected ~6.2, got {result}"
    print('Test 5a: Decimal addition (3.5 + 2.7) = 6.2')
    test_results.append(("Decimal", "PASS"))
except Exception as e:
    print(f'Test 5a: Decimal failed - {e}')
    test_results.append(("Decimal", f"FAIL: {e}"))

# Test 6: Negative numbers (unary minus)
try:
    result = RestrictedASTEvaluator.parse_and_evaluate("-5 + 3")
    assert result == -2, f"Expected -2, got {result}"
    print('Test 6a: Unary minus (-5 + 3) = -2')
    test_results.append(("Unary Minus", "PASS"))
except Exception as e:
    print(f'Test 6a: Unary minus failed - {e}')
    test_results.append(("Unary Minus", f"FAIL: {e}"))

# Test 7: Nested unary minus
try:
    result = RestrictedASTEvaluator.parse_and_evaluate("--5 + 3")
    assert result == 8, f"Expected 8, got {result}"
    print('Test 7a: Double unary (--) -5 + 3 = 8')
    test_results.append(("Double Unary", "PASS"))
except Exception as e:
    print(f'Test 7a: Double unary failed - {e}')
    test_results.append(("Double Unary", f"FAIL: {e}"))

# Test 8: Complex expression
try:
    result = RestrictedASTEvaluator.parse_and_evaluate("(2 + 3) * (4 - 1)")
    assert result == 15, f"Expected 15, got {result}"
    print('Test 8a: Complex expression ((2+3)*(4-1)) = 15')
    test_results.append(("Complex Expression", "PASS"))
except Exception as e:
    print(f'Test 8a: Complex expression failed - {e}')
    test_results.append(("Complex Expression", f"FAIL: {e}"))

# Test 9: Division by zero - should raise ZeroDivisionError
try:
    result = RestrictedASTEvaluator.parse_and_evaluate("10 / 0")
    print(f'Test 9a: Division by zero should have raised exception, got {result}')
    test_results.append(("Division by Zero", "FAIL"))
except ZeroDivisionError:
    print('Test 9a: Division by zero correctly raises ZeroDivisionError')
    test_results.append(("Division by Zero", "PASS"))

# Test 10: Rejection of variable names
try:
    result = RestrictedASTEvaluator.parse_and_evaluate("x + y")
    print(f'Test 10a: Variable names should be rejected, got {result}')
    test_results.append(("Variable Names", "FAIL"))
except (ValueError, SyntaxError):
    print('Test 10a: Variable names correctly rejected')
    test_results.append(("Variable Names", "PASS"))

# Test 11: Rejection of function calls
try:
    result = RestrictedASTEvaluator.parse_and_evaluate("sin(5)")
    print(f'Test 11a: Function calls should be rejected, got {result}')
    test_results.append(("Function Calls", "FAIL"))
except (ValueError, SyntaxError):
    print('Test 11a: Function calls correctly rejected')
    test_results.append(("Function Calls", "PASS"))

# Test 12: Rejection of bitwise operators
try:
    result = RestrictedASTEvaluator.parse_and_evaluate("3 & 4")
    print(f'Test 12a: Bitwise operators should be rejected, got {result}')
    test_results.append(("Bitwise Operators", "FAIL"))
except (ValueError, SyntaxError):
    print('Test 12a: Bitwise operators correctly rejected')
    test_results.append(("Bitwise Operators", "PASS"))

# Test 13: Rejection of exponentiation
try:
    result = RestrictedASTEvaluator.parse_and_evaluate("2 ** 3")
    print(f'Test 13a: Exponentiation should be rejected, got {result}')
    test_results.append(("Exponentiation", "FAIL"))
except (ValueError, SyntaxError):
    print('Test 13a: Exponentiation correctly rejected')
    test_results.append(("Exponentiation", "PASS"))

# Test 14: Negative division result
try:
    result = RestrictedASTEvaluator.parse_and_evaluate("-10 / 2")
    assert result == -5.0, f"Expected -5.0, got {result}"
    print('Test 14a: Negative division (-10 / 2) = -5.0')
    test_results.append(("Negative Division", "PASS"))
except Exception as e:
    print(f'Test 14a: Negative division failed - {e}')
    test_results.append(("Negative Division", f"FAIL: {e}"))

# Test 15: Invalid keyboard input
try:
    result = RestrictedASTEvaluator.parse_and_evaluate("keyboard_input_simulation: 8 + 9")
    print(f'Test 15a: Invalid keyboard input accepted: {result}')
    test_results.append(("Keyboard Input Validation", "FAIL"))
except (ValueError, SyntaxError):
    print('Test 15a: Invalid keyboard input correctly rejected')
    test_results.append(("Keyboard Input Validation", "PASS"))

# Test 16: Float division with decimal result
try:
    result = RestrictedASTEvaluator.parse_and_evaluate("7 / 3")
    assert abs(result - 2.3333333333) < 0.0001, f"Expected ~2.333..., got {result}"
    print(f'Test 16a: Float division (7 / 3) = {result}')
    test_results.append(("Float Division", "PASS"))
except Exception as e:
    print(f'Test 16a: Float division failed - {e}')
    test_results.append(("Float Division", f"FAIL: {e}"))

# Test 17: String constant rejection
try:
    result = RestrictedASTEvaluator.parse_and_evaluate('"hello"')
    print(f'Test 17a: String constants should be rejected, got {result}')
    test_results.append(("String Constants", "FAIL"))
except ValueError as e:
    if "Non-numeric" in str(e):
        print('Test 17a: String constants correctly rejected')
        test_results.append(("String Constants", "PASS"))
    else:
        print(f'Test 17a: Wrong error message: {e}')
        test_results.append(("String Constants", f"FAIL: {e}"))

# Test 18: Boolean constant rejection
try:
    result = RestrictedASTEvaluator.parse_and_evaluate("True + False")
    print(f'Test 18a: Boolean constants should be rejected, got {result}')
    test_results.append(("Boolean Constants", "FAIL"))
except ValueError as e:
    error_msg = str(e)
    # Accept either "Non-numeric" or "Boolean constants are not allowed" messages
    if "Non-numeric" in error_msg or "Boolean" in error_msg:
        print('Test 18a: Boolean constants correctly rejected')
        test_results.append(("Boolean Constants", "PASS"))
    else:
        print(f'Test 18a: Wrong error message: {e}')
        test_results.append(("Boolean Constants", f"FAIL: {e}"))

# Print summary
print("\n" + "="*60)
print("TEST SUMMARY")
print("="*60)

passed = sum(1 for _, status in test_results if status == "PASS")
failed = sum(1 for _, status in test_results if "FAIL" in str(status))
unexpected = sum(1 for _, status in test_results if "?" in status)

print(f"Total tests: {len(test_results)}")
print(f"Passed: {passed}")
print(f"Failed: {failed}")
print(f"Unexpected errors: {unexpected}")

print("\nResults:")
for test_name, result in test_results:
    status_icon = 'PASS' if "PASS" in str(result) else "FAIL"
    print(f'  [{status_icon}] {test_name}: {result}')

print("="*60)
