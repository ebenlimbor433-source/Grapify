using System;
using TestLib;

namespace TestApp
{
    public class Program
    {
        public static void Main()
        {
            var calc = new Calculator();
            int result = calc.Add(1, 2);          // cross-project call: App → Lib
            int result2 = calc.Multiply(3, 4);    // cross-project call: App → Lib
            Console.WriteLine(result + result2);
        }
    }
}
