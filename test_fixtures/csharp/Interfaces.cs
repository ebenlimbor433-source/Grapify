// Test fixture for interface and struct support

using System.Collections.Generic;

namespace TestNamespace
{
    public interface IRepository
    {
        void Save<T>(T entity);
        T GetById<T>(int id);
    }

    public struct Point
    {
        public int X { get; set; }
        public int Y { get; set; }

        public Point(int x, int y)
        {
            X = x;
            Y = y;
        }

        public double DistanceTo(Point other)
        {
            int dx = X - other.X;
            int dy = Y - other.Y;
            return System.Math.Sqrt(dx * dx + dy * dy);
        }
    }

    public enum Status
    {
        Unknown,
        Active,
        Inactive,
        Suspended
    }
}