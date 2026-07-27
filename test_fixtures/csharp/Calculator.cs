// Test fixture for csharp_deep integration testing
// Tests: class, method, property, field, inheritance, method calls

using System;
using System.Collections.Generic;

namespace TestNamespace
{
    // Test class with various members
    public class Calculator
    {
        private int _value;
        public static int InstanceCount { get; private set; }

        public Calculator(int initialValue)
        {
            _value = initialValue;
            InstanceCount++;
        }

        public int Add(int a, int b)
        {
            return a + b;
        }

        public int Multiply(int a, int b)
        {
            // Nested call
            int result = 0;
            for (int i = 0; i < b; i++)
            {
                result = Add(result, a);
            }
            return result;
        }

        public void PrintValue()
        {
            Console.WriteLine($"Value: {_value}");
        }
    }

    // Test inheritance
    public class AdvancedCalculator : Calculator
    {
        public AdvancedCalculator(int initialValue) : base(initialValue)
        {
        }

        public int Power(int baseNum, int exponent)
        {
            if (exponent == 0) return 1;
            return Multiply(baseNum, Power(baseNum, exponent - 1));
        }
    }

    // Test partial class (defined in multiple files)
    public partial class Service
    {
        public void Initialize()
        {
            Console.WriteLine("Service initialized");
        }
    }
}