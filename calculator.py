import tkinter as tk
from tkinter import ttk, messagebox
import ast
import operator
import sys
import traceback


class RestrictedASTEvaluator:
    """
    Restricted AST-based arithmetic evaluator.
    Supports only: numeric constants, +, -, *, /, and unary minus.
    Rejects all other operations and expressions.
    """
    
    # Safe operators mapping
    SAFE_OPERATORS = {
        ast.Add: operator.add,
        ast.Sub: operator.sub,
        ast.Mult: operator.mul,
        ast.Div: operator.truediv,
        ast.USub: operator.neg,
        ast.UAdd: operator.pos,
    }
    
    @classmethod
    def parse_and_evaluate(cls, expression):
        """
        Parse and evaluate an expression using AST.
        Only allows numeric literals and basic arithmetic operators.
        
        Args:
            expression: A string containing the mathematical expression
            
        Returns:
            The result of the evaluation, or raises ValueError if expression is unsafe
            
        Raises:
            ZeroDivisionError: If division by zero occurs (not wrapped)
            ValueError: For all other errors including syntax errors
        """
        try:
            # Parse the expression into an AST
            tree = ast.parse(expression)
            
            # Check that the entire expression is just one statement (an expression statement)
            if len(tree.body) != 1:
                raise ValueError("Multiple expressions not allowed")
            
            stmt = tree.body[0]
            
            # Only allow Expression nodes at the top level
            if not isinstance(stmt, ast.Expr):
                raise ValueError(f"Unexpected statement type: {type(stmt).__name__}")
            
            expr = stmt.value
            
            # Now recursively evaluate the expression with strict checks
            result = cls._safe_eval(expr)
            return result
            
        except SyntaxError as e:
            raise ValueError(f"Syntax error: {e}")
        except ZeroDivisionError:
            # Re-raise ZeroDivisionError directly, don't wrap it
            raise
        except Exception as e:
            error_str = str(e)
            # Check if boolean was rejected by _safe_eval and re-raise with proper message
            if "bool" in error_str.lower() and "non-numeric" not in error_str.lower():
                raise ValueError("Boolean constants are not allowed. Only numeric values are supported.")
            raise ValueError(f"Evaluation error: {e}")
    
    @classmethod
    def _safe_eval(cls, node):
        """
        Recursively evaluate an AST node with strict type checking.
        
        Args:
            node: An AST node to evaluate
            
        Returns:
            The evaluated result
            
        Raises:
            ValueError: If the node type is not allowed or if division by zero occurs
        """
        if isinstance(node, ast.Constant):  # Python 3.8+
            # Reject boolean constants first (bool is subclass of int in Python)
            if isinstance(node.value, bool):
                raise ValueError(f"Boolean constant rejected: {type(node.value).__name__}")
            # Only allow numeric constants (int, float) for Python 3.14 compatibility
            if isinstance(node.value, (int, float)):
                return node.value
            else:
                raise ValueError(f"Non-numeric constant rejected: {type(node.value).__name__}")
        
        elif isinstance(node, ast.BinOp):
            left = cls._safe_eval(node.left)
            right = cls._safe_eval(node.right)
            
            # Check the operator type
            if isinstance(node.op, ast.Add):
                return cls.SAFE_OPERATORS[ast.Add](left, right)
            elif isinstance(node.op, ast.Sub):
                return cls.SAFE_OPERATORS[ast.Sub](left, right)
            elif isinstance(node.op, ast.Mult):
                return cls.SAFE_OPERATORS[ast.Mult](left, right)
            elif isinstance(node.op, ast.Div):
                if right == 0:
                    raise ZeroDivisionError("Division by zero is not allowed")
                return cls.SAFE_OPERATORS[ast.Div](left, right)
            else:
                # Reject any other binary operator
                op_type = type(node.op).__name__
                raise ValueError(f"Operator '{op_type}' is not allowed. Only +, -, *, / are supported.")
        
        elif isinstance(node, ast.UnaryOp):
            operand = cls._safe_eval(node.operand)
            
            if isinstance(node.op, ast.USub):
                return cls.SAFE_OPERATORS[ast.USub](operand)
            elif isinstance(node.op, ast.UAdd):
                return cls.SAFE_OPERATORS[ast.UAdd](operand)
            else:
                op_type = type(node.op).__name__
                raise ValueError(f"Unary operator '{op_type}' is not allowed. Only unary minus and unary plus are supported.")
        
        # Reject any other AST node type
        node_type = type(node).__name__
        raise ValueError(f"Node type '{node_type}' is not allowed. Only numeric literals and +, -, *, / operators are supported.")


class CalculatorApp:
    """Main calculator application with dark theme."""
    
    def __init__(self, root):
        self.root = root
        self.expression_var = tk.StringVar()
        self.setup_window()
        self.create_widgets()
        
    def setup_window(self):
        """Initialize and configure the main application window."""
        self.root.title("Calculator - Restricted AST Evaluator")
        window_width = 350
        window_height = 500
        self.root.geometry(f"{window_width}x{window_height}")
        self.root.minsize(300, 400)
        self.configure_dark_theme()
    
    def center_window(self):
        """Center the window on the screen."""
        width = 350
        height = 500
        x = self.root.winfo_screenwidth() // 2 - width // 2
        y = self.root.winfo_screenheight() // 2 - height // 2
        self.root.geometry(f"{width}x{height}+{x}+{y}")
    
    def configure_dark_theme(self):
        """Configure dark theme styling."""
        bg_color = "#1e1e1e"
        frame_bg = "#2d2d2d"
        button_bg = "#3d3d3d"
        self.root.configure(bg=bg_color)
        ttk.Style().configure('.TFrame', background='#2d2d2d')
    
    def create_widgets(self):
        """Create all calculator widgets."""
        # Display area at top
        display_frame = ttk.Frame(self.root, padding="5")
        display_frame.pack(fill=tk.X)
        
        self.display = tk.Entry(
            display_frame, 
            font=('Arial', 24),
            textvariable=self.expression_var,
            justify='right'
        )
        self.display.pack(fill=tk.X, ipady=15)
        
        # Button frame with grid layout
        buttons_frame = ttk.Frame(self.root, padding="2")
        buttons_frame.pack(fill=tk.BOTH, expand=True)
        
        # Define button layout (7x4 grid for 28 buttons + delete/clear)
        row_config = {"padx": 5, "pady": 5}
        
        # Number buttons 0-9 and decimal point
        for i in range(10):
            num = str(i)
            tk.Button(
                buttons_frame,
                text=num,
                width=6, height=3, font=('Arial', 20),
                command=lambda n=num: self.append_to_display(n),
                bg='#3d3d3d', fg='white'
            ).grid(row=i+1, column=2, columnspan=1, **row_config)
        
        # Decimal point
        tk.Button(
            buttons_frame,
            text='.',
            width=6, height=3, font=('Arial', 20),
            command=lambda: self.append_to_display('.'),
            bg='#4d4d4d'
        ).grid(row=5, column=2, **row_config)
        
        # Operator buttons (+, -, *, /)
        for idx, op in enumerate(['+', '-', '*', '/']):
            tk.Button(
                buttons_frame,
                text=op,
                width=6, height=3, font=('Arial', 18),
                command=lambda o=op: self.append_to_display(o),
                bg='#4d4d4d'
            ).grid(row=idx+2, column=1, **row_config)
        
        # Equals button
        tk.Button(
            buttons_frame,
            text='=',
            width=6, height=3, font=('Arial', 20),
            command=self.evaluate_expression,
            bg='#5a9'
        ).grid(row=5, column=1, **row_config)
        
        # Clear/Delete button
        tk.Button(
            buttons_frame,
            text='C',
            width=6, height=3, font=('Arial', 20),
            command=self.clear_display,
            bg='#944'
        ).grid(row=6, column=1, **row_config)
        
        # Left side for additional buttons or instructions
        info_frame = ttk.Frame(self.root, padding="5")
        info_frame.pack(fill=tk.X)
        
        tk.Label(
            info_frame,
            text="Supported: +, -, *, /",
            font=('Arial', 12),
            bg='#1e1e1e'
        ).pack(anchor='w')
    
    def append_to_display(self, value):
        """Append a character to the display."""
        self.expression_var.set(self.expression_var.get() + str(value))
    
    def clear_display(self):
        """Clear the display."""
        self.expression_var.set('')
    
    def evaluate_expression(self):
        """Evaluate the current expression safely."""
        expression = self.expression_var.get().strip()
        
        if not expression:
            return
        
        try:
            result = RestrictedASTEvaluator.parse_and_evaluate(expression)
            # Format result nicely (avoid long decimals)
            if isinstance(result, float):
                # Check if it's a whole number
                if result == int(result):
                    result = int(result)
                else:
                    # Limit decimal places to avoid scientific notation issues
                    result = round(result, 10)
            
            self.expression_var.set(str(result))
            
        except ZeroDivisionError as e:
            self.expression_var.set("Error: Division by zero")
            messagebox.showerror("Error", str(e))
            
        except ValueError as e:
            self.expression_var.set(f"Error: {str(e)[:50]}")
            print(f"Evaluation error: {e}")
        
        except Exception as e:
            self.expression_var.set(f"Error: {type(e).__name__}")
            print(f"Unexpected error: {e}")
            traceback.print_exc()


class TestRunner:
    """Comprehensive test runner for the RestrictedASTEvaluator."""
    
    @staticmethod
    def run_all_tests():
        """Run all tests and report results."""
        print("\n" + "="*60)
        print("Running AST-Based Arithmetic Evaluator Tests")
        print("="*60 + "\n")
        
        test_results = []
        
        # Test 1: Basic addition
        try:
            result = RestrictedASTEvaluator.parse_and_evaluate("3 + 4")
            assert result == 7, f"Expected 7, got {result}"
            print("✓ Test 1a: Basic addition (3 + 4) = 7")
            test_results.append(("Addition", "PASS"))
        except Exception as e:
            print(f"✗ Test 1a: Addition failed - {e}")
            test_results.append(("Addition", f"FAIL: {e}"))
        
        # Test 2: Basic subtraction
        try:
            result = RestrictedASTEvaluator.parse_and_evaluate("10 - 3")
            assert result == 7, f"Expected 7, got {result}"
            print("✓ Test 2a: Basic subtraction (10 - 3) = 7")
            test_results.append(("Subtraction", "PASS"))
        except Exception as e:
            print(f"✗ Test 2a: Subtraction failed - {e}")
            test_results.append(("Subtraction", f"FAIL: {e}"))
        
        # Test 3: Basic multiplication
        try:
            result = RestrictedASTEvaluator.parse_and_evaluate("6 * 7")
            assert result == 42, f"Expected 42, got {result}"
            print("✓ Test 3a: Basic multiplication (6 * 7) = 42")
            test_results.append(("Multiplication", "PASS"))
        except Exception as e:
            print(f"✗ Test 3a: Multiplication failed - {e}")
            test_results.append(("Multiplication", f"FAIL: {e}"))
        
        # Test 4: Basic division
        try:
            result = RestrictedASTEvaluator.parse_and_evaluate("20 / 4")
            assert result == 5.0, f"Expected 5.0, got {result}"
            print("✓ Test 4a: Basic division (20 / 4) = 5.0")
            test_results.append(("Division", "PASS"))
        except Exception as e:
            print(f"✗ Test 4a: Division failed - {e}")
            test_results.append(("Division", f"FAIL: {e}"))
        
        # Test 5: Decimal numbers
        try:
            result = RestrictedASTEvaluator.parse_and_evaluate("3.5 + 2.7")
            assert abs(result - 6.2) < 0.0001, f"Expected ~6.2, got {result}"
            print("✓ Test 5a: Decimal addition (3.5 + 2.7) = 6.2")
            test_results.append(("Decimal", "PASS"))
        except Exception as e:
            print(f"✗ Test 5a: Decimal failed - {e}")
            test_results.append(("Decimal", f"FAIL: {e}"))
        
        # Test 6: Negative numbers (unary minus)
        try:
            result = RestrictedASTEvaluator.parse_and_evaluate("-5 + 3")
            assert result == -2, f"Expected -2, got {result}"
            print("✓ Test 6a: Unary minus (-5 + 3) = -2")
            test_results.append(("Unary Minus", "PASS"))
        except Exception as e:
            print(f"✗ Test 6a: Unary minus failed - {e}")
            test_results.append(("Unary Minus", f"FAIL: {e}"))
        
        # Test 7: Nested unary minus
        try:
            result = RestrictedASTEvaluator.parse_and_evaluate("--5 + 3")
            assert result == 8, f"Expected 8, got {result}"
            print("✓ Test 7a: Double unary (--) -5 + 3 = 8")
            test_results.append(("Double Unary", "PASS"))
        except Exception as e:
            print(f"✗ Test 7a: Double unary failed - {e}")
            test_results.append(("Double Unary", f"FAIL: {e}"))
        
        # Test 8: Complex expression
        try:
            result = RestrictedASTEvaluator.parse_and_evaluate("(2 + 3) * (4 - 1)")
            assert result == 15, f"Expected 15, got {result}"
            print("✓ Test 8a: Complex expression ((2+3)*(4-1)) = 15")
            test_results.append(("Complex Expression", "PASS"))
        except Exception as e:
            print(f"✗ Test 8a: Complex expression failed - {e}")
            test_results.append(("Complex Expression", f"FAIL: {e}"))
        
        # Test 9: Division by zero - should raise ZeroDivisionError
        try:
            result = RestrictedASTEvaluator.parse_and_evaluate("10 / 0")
            print(f"✗ Test 9a: Division by zero should have raised exception, got {result}")
            test_results.append(("Division by Zero", f"FAIL: Should raise ZeroDivisionError"))
        except ZeroDivisionError:
            print("✓ Test 9a: Division by zero correctly raises ZeroDivisionError")
            test_results.append(("Division by Zero", "PASS"))
        
        # Test 10: Rejection of variable names (invalid AST)
        try:
            result = RestrictedASTEvaluator.parse_and_evaluate("x + y")
            print(f"✗ Test 10a: Variable names should be rejected, got {result}")
            test_results.append(("Variable Names", f"FAIL: Should reject variables"))
        except (ValueError, SyntaxError) as e:
            if "Name" in str(type(e)):
                print("✓ Test 10a: Variable names correctly rejected")
                test_results.append(("Variable Names", "PASS"))
            else:
                print(f"? Test 10a: Error type unexpected - {type(e).__name__}: {e}")
                test_results.append(("Variable Names", f"UNEXPECTED: {type(e).__name__}"))
        
        # Test 11: Rejection of function calls (invalid AST)
        try:
            result = RestrictedASTEvaluator.parse_and_evaluate("sin(5)")
            print(f"✗ Test 11a: Function calls should be rejected, got {result}")
            test_results.append(("Function Calls", f"FAIL: Should reject functions"))
        except (ValueError, SyntaxError) as e:
            print("✓ Test 11a: Function calls correctly rejected")
            test_results.append(("Function Calls", "PASS"))
        
        # Test 12: Rejection of bitwise operators (invalid AST)
        try:
            result = RestrictedASTEvaluator.parse_and_evaluate("3 & 4")
            print(f"✗ Test 12a: Bitwise operators should be rejected, got {result}")
            test_results.append(("Bitwise Operators", f"FAIL: Should reject bitwise ops"))
        except (ValueError, SyntaxError) as e:
            print("✓ Test 12a: Bitwise operators correctly rejected")
            test_results.append(("Bitwise Operators", "PASS"))
        
        # Test 13: Rejection of exponentiation (invalid AST for this evaluator)
        try:
            result = RestrictedASTEvaluator.parse_and_evaluate("2 ** 3")
            print(f"✗ Test 13a: Exponentiation should be rejected, got {result}")
            test_results.append(("Exponentiation", f"FAIL: Should reject **"))
        except (ValueError, SyntaxError) as e:
            print("✓ Test 13a: Exponentiation correctly rejected")
            test_results.append(("Exponentiation", "PASS"))
        
        # Test 14: Negative division result
        try:
            result = RestrictedASTEvaluator.parse_and_evaluate("-10 / 2")
            assert result == -5.0, f"Expected -5.0, got {result}"
            print("✓ Test 14a: Negative division (-10 / 2) = -5.0")
            test_results.append(("Negative Division", "PASS"))
        except Exception as e:
            print(f"✗ Test 14a: Negative division failed - {e}")
            test_results.append(("Negative Division", f"FAIL: {e}"))
        
        # Test 15: Keyboard input simulation (simulate string input)
        try:
            result = RestrictedASTEvaluator.parse_and_evaluate("keyboard_input_simulation: 8 + 9")
            # This should fail since it's not a valid math expression
            print(f"✗ Test 15a: Invalid keyboard input accepted: {result}")
            test_results.append(("Keyboard Input Validation", "FAIL"))
        except (ValueError, SyntaxError) as e:
            print("✓ Test 15a: Invalid keyboard input correctly rejected")
            test_results.append(("Keyboard Input Validation", "PASS"))
        
        # Test 16: Float division with decimal result
        try:
            result = RestrictedASTEvaluator.parse_and_evaluate("7 / 3")
            assert abs(result - 2.3333333333) < 0.0001, f"Expected ~2.333..., got {result}"
            print(f"✓ Test 16a: Float division (7 / 3) = {result}")
            test_results.append(("Float Division", "PASS"))
        except Exception as e:
            print(f"✗ Test 16a: Float division failed - {e}")
            test_results.append(("Float Division", f"FAIL: {e}"))
        
        # Print summary
        print("\n" + "="*60)
        print("TEST SUMMARY")
        print("="*60)
        
        passed = sum(1 for _, status in test_results if status == "PASS")
        failed = sum(1 for _, status in test_results if status.startswith("FAIL"))
        unexpected = sum(1 for _, status in test_results if "UNEXPECTED" in status)
        
        print(f"Total tests: {len(test_results)}")
        print(f"Passed: {passed}")
        print(f"Failed: {failed}")
        print(f"Unexpected errors: {unexpected}")
        
        print("\nResults:")
        for test_name, result in test_results:
            status_icon = "✓" if "PASS" in result else "✗" if "FAIL" in result else "?"
            print(f"  {status_icon} {test_name}: {result}")
        
        print("="*60)
        
        return test_results


def main():
    """Main entry point for the calculator application."""
    root = tk.Tk()
    
    app = CalculatorApp(root)
    
    root.lift()
    root.attributes('-topmost', True)
    root.after(500, lambda: root.attributes('-topmost', False))
    
    return root


if __name__ == "__main__":
    try:
        root = main()
        root.mainloop()
    except Exception as e:
        print(f"Error occurred: {e}")
        traceback.print_exc()
