"""Lightweight matrix/vector math for FBX processing."""
import math
import numpy as np


class Matrix4:
    """4×4 matrix stored as 16-element numpy array in row-major order."""

    __slots__ = ("_m",)

    def __init__(self, values=None):
        if values is None:
            self._m = np.eye(4, dtype=np.float64).ravel()
        elif isinstance(values, np.ndarray) and values.shape == (16,):
            self._m = values.copy()
        elif isinstance(values, (list, tuple)) and len(values) == 16:
            self._m = np.array(values, dtype=np.float64)
        else:
            raise TypeError("Matrix4 expects a 16-element sequence or None")

    @staticmethod
    def identity():
        return Matrix4()

    @staticmethod
    def from_list(flat):
        """FBX BindPose stores: [R | 0; T | 1] row-major (T at last row).
        Rearrange to D3D row-major: move T from [12,13,14] to column 3 = [3,7,11]
        (move projective column [3,7,11] to last row [12,13,14]).
        Rotation stays as R_rows at [0,1,2], [4,5,6], [8,9,10].
        This matches rotate_curse.md convention (R_rows + T at [3,7,11])."""
        arr = list(flat)
        # flat layout: [R_00,R_01,R_02,0, R_10,R_11,R_12,0, R_20,R_21,R_22,0, T_x,T_y,T_z,1]
        # goal:         [R_00,R_01,R_02,Tx, R_10,R_11,R_12,Ty, R_20,R_21,R_22,Tz, 0,0,0,1]
        result = arr[:3] + [arr[12]] + arr[4:7] + [arr[13]] + arr[8:11] + [arr[14]] + [0, 0, 0, 1]
        return Matrix4(result)

    def to_list(self):
        return self._m.tolist()

    def copy(self):
        return Matrix4(self._m.copy())

    def __matmul__(self, other):
        if not isinstance(other, Matrix4):
            return NotImplemented
        result = np.dot(self._m.reshape(4, 4), other._m.reshape(4, 4))
        return Matrix4(result.ravel())

    def __mul__(self, scalar):
        return Matrix4(self._m * scalar)

    def __rmul__(self, scalar):
        return Matrix4(self._m * scalar)

    def inverted_safe(self):
        try:
            inv = np.linalg.inv(self._m.reshape(4, 4))
            return Matrix4(inv.ravel())
        except np.linalg.LinAlgError:
            return Matrix4.identity()

    def to_translation(self):
        # After from_list transpose, T at column 3 = [3,7,11]
        return (float(self._m[3]), float(self._m[7]), float(self._m[11]))

    def to_quaternion(self):
        m = self._m.reshape(4, 4)
        trace = m[0, 0] + m[1, 1] + m[2, 2]
        if trace > 0:
            s = 0.5 / math.sqrt(trace + 1.0)
            w = 0.25 / s
            x = (m[2, 1] - m[1, 2]) * s
            y = (m[0, 2] - m[2, 0]) * s
            z = (m[1, 0] - m[0, 1]) * s
        else:
            d0 = m[0, 0]
            d1 = m[1, 1]
            d2 = m[2, 2]
            if d0 > d1 and d0 > d2:
                s = 2.0 * math.sqrt(1.0 + d0 - d1 - d2)
                w = (m[2, 1] - m[1, 2]) / s
                x = 0.25 * s
                y = (m[0, 1] + m[1, 0]) / s
                z = (m[0, 2] + m[2, 0]) / s
            elif d1 > d2:
                s = 2.0 * math.sqrt(1.0 + d1 - d0 - d2)
                w = (m[0, 2] - m[2, 0]) / s
                x = (m[0, 1] + m[1, 0]) / s
                y = 0.25 * s
                z = (m[1, 2] + m[2, 1]) / s
            else:
                s = 2.0 * math.sqrt(1.0 + d2 - d0 - d1)
                w = (m[1, 0] - m[0, 1]) / s
                x = (m[0, 2] + m[2, 0]) / s
                y = (m[1, 2] + m[2, 1]) / s
                z = 0.25 * s
        return Quaternion(w, x, y, z)

    def decompose(self):
        m = self._m.reshape(4, 4)
        t = m[0:3, 3].copy()
        r = m[0:3, 0:3].copy()
        return t, r

    def __repr__(self):
        return f"Matrix4({self._m.reshape(4,4).tolist()})"


class Vector3:
    __slots__ = ("x", "y", "z")

    def __init__(self, x=0.0, y=0.0, z=0.0):
        self.x = float(x)
        self.y = float(y)
        self.z = float(z)

    @staticmethod
    def from_list(v):
        return Vector3(v[0], v[1], v[2])

    def to_list(self):
        return [self.x, self.y, self.z]

    def __add__(self, other):
        return Vector3(self.x + other.x, self.y + other.y, self.z + other.z)

    def __sub__(self, other):
        return Vector3(self.x - other.x, self.y - other.y, self.z - other.z)

    def __mul__(self, s):
        return Vector3(self.x * s, self.y * s, self.z * s)

    def __rmul__(self, s):
        return Vector3(self.x * s, self.y * s, self.z * s)

    def __neg__(self):
        return Vector3(-self.x, -self.y, -self.z)

    def dot(self, other):
        return self.x * other.x + self.y * other.y + self.z * other.z

    def cross(self, other):
        return Vector3(
            self.y * other.z - self.z * other.y,
            self.z * other.x - self.x * other.z,
            self.x * other.y - self.y * other.x,
        )

    def length(self):
        return math.sqrt(self.x * self.x + self.y * self.y + self.z * self.z)

    def normalize(self):
        ln = self.length()
        if ln > 0:
            return Vector3(self.x / ln, self.y / ln, self.z / ln)
        return Vector3()

    def __repr__(self):
        return f"Vector3({self.x:.6f}, {self.y:.6f}, {self.z:.6f})"


class Quaternion:
    __slots__ = ("w", "x", "y", "z")

    def __init__(self, w=1.0, x=0.0, y=0.0, z=0.0):
        self.w = float(w)
        self.x = float(x)
        self.y = float(y)
        self.z = float(z)

    def normalized(self):
        ln = math.sqrt(self.w * self.w + self.x * self.x + self.y * self.y + self.z * self.z)
        if ln > 0:
            return Quaternion(self.w / ln, self.x / ln, self.y / ln, self.z / ln)
        return Quaternion()

    def to_matrix(self):
        q = self.normalized()
        w, x, y, z = q.w, q.x, q.y, q.z
        xx, xy, xz = x * x, x * y, x * z
        yy, yz, zz = y * y, y * z, z * z
        wx, wy, wz = w * x, w * y, w * z
        m = [
            1.0 - 2.0 * (yy + zz), 2.0 * (xy - wz), 2.0 * (xz + wy), 0.0,
            2.0 * (xy + wz), 1.0 - 2.0 * (xx + zz), 2.0 * (yz - wx), 0.0,
            2.0 * (xz - wy), 2.0 * (yz + wx), 1.0 - 2.0 * (xx + yy), 0.0,
            0.0, 0.0, 0.0, 1.0,
        ]
        return Matrix4.from_list(m)

    def __mul__(self, other):
        w1, x1, y1, z1 = self.w, self.x, self.y, self.z
        w2, x2, y2, z2 = other.w, other.x, other.y, other.z
        return Quaternion(
            w1 * w2 - x1 * x2 - y1 * y2 - z1 * z2,
            w1 * x2 + x1 * w2 + y1 * z2 - z1 * y2,
            w1 * y2 - x1 * z2 + y1 * w2 + z1 * x2,
            w1 * z2 + x1 * y2 - y1 * x2 + z1 * w2,
        )

    def __repr__(self):
        return f"Quaternion({self.w:.6f}, {self.x:.6f}, {self.y:.6f}, {self.z:.6f})"
