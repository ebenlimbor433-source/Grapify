// Test fixture for partial class support
// This file defines the second part of the partial class Service

using System;

namespace TestNamespace
{
    // Partial class extension (second part)
    public partial class Service
    {
        public void Start()
        {
            Initialize();
            Console.WriteLine("Service started");
        }

        public void Stop()
        {
            Console.WriteLine("Service stopped");
        }
    }
}