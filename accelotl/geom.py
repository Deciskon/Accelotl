"""Rotations and rigid transforms (3x3 row-major tuples, mm, degrees).

Rotation strings follow G4beamline: `X(a),Y(b),Z(c)` rotates the object by a about
x, then by b about y, then by c about z, all about the fixed parent axes, so the
matrix is R = Rz(c) Ry(b) Rx(a) (standard right-handed active rotations). This
was verified on all 187 placements of the reference g4bl viewer (see
reference/VIEWER_SPEC.md). A transform maps local to parent: p' = R p + t.
"""
import math

I3 = (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)


def mmul(A, B):
    return tuple(sum(A[3 * i + k] * B[3 * k + j] for k in range(3)) for i in range(3) for j in range(3))


def mvec(A, v):
    return (A[0] * v[0] + A[1] * v[1] + A[2] * v[2],
            A[3] * v[0] + A[4] * v[1] + A[5] * v[2],
            A[6] * v[0] + A[7] * v[1] + A[8] * v[2])


def mT(A):
    return (A[0], A[3], A[6], A[1], A[4], A[7], A[2], A[5], A[8])


def rot(axis, deg):
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    if axis == "X":
        return (1.0, 0.0, 0.0, 0.0, c, -s, 0.0, s, c)
    if axis == "Y":
        return (c, 0.0, s, 0.0, 1.0, 0.0, -s, 0.0, c)
    return (c, -s, 0.0, s, c, 0.0, 0.0, 0.0, 1.0)


def rotation_matrix(ops):
    """[('X', a), ('Y', b), ...] -> R = ... Ry(b) Rx(a)"""
    R = I3
    for axis, deg in ops:
        R = mmul(rot(axis, deg), R)
    return R


def decompose_xyz(R):
    """(a, b, c) in degrees with R = Rz(c) Ry(b) Rx(a), i.e. the string X(a),Y(b),Z(c)."""
    sb = max(-1.0, min(1.0, -R[6]))
    b = math.asin(sb)
    if abs(math.cos(b)) > 1e-12:
        a = math.atan2(R[7], R[8])
        c = math.atan2(R[3], R[0])
    else:                       # gimbal lock: put everything into a
        c = 0.0
        a = math.atan2(-R[5], R[4])
    return tuple(math.degrees(x) for x in (a, b, c))


def rotation_string(R, digits=12):
    """Shortest X(),Y(),Z() string for R (empty for the identity)."""
    from .expr import fmt
    parts = []
    for axis, ang in zip("XYZ", decompose_xyz(R)):
        ang = float(f"{ang:.{digits}g}")
        if abs(ang) > 1e-12:
            parts.append(f"{axis}({fmt(ang)})")
    return ",".join(parts)


def is_rotation(R, tol=1e-9):
    P = mmul(R, mT(R))
    return all(abs(P[i] - I3[i]) < tol for i in range(9))


class Transform:
    __slots__ = ("R", "t")

    def __init__(self, R=I3, t=(0.0, 0.0, 0.0)):
        self.R = tuple(float(x) for x in R)
        self.t = tuple(float(x) for x in t)

    def __matmul__(self, other):          # self ∘ other: apply other first
        return Transform(mmul(self.R, other.R), [a + b for a, b in zip(mvec(self.R, other.t), self.t)])

    def apply(self, p):
        return tuple(a + b for a, b in zip(mvec(self.R, p), self.t))

    def inverse(self):
        Rt = mT(self.R)
        return Transform(Rt, [-x for x in mvec(Rt, self.t)])

    @staticmethod
    def translation(t):
        return Transform(I3, t)

    def is_identity(self, tol=1e-12):
        return all(abs(a - b) < tol for a, b in zip(self.R, I3)) and all(abs(x) < tol for x in self.t)

    def as_dict(self):
        return {"rotation": list(self.R), "position": list(self.t)}

    def __repr__(self):
        return f"Transform(R={self.R}, t={self.t})"
