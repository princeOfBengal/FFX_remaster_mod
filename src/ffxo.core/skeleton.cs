namespace FFXO.Core;

/// <summary>
///     Live skeleton of an actor, read from its runtime PMeshInstance. Matrices in memory are column-major with the
///     translation in elements 12..14 (as in the .dae.phyre files); loading those 16 floats into a
///     <see cref="Matrix4x4"/> gives the row-vector form, so a joint's world matrix is <c>local * parent_world</c>.
///     m_currentPose holds LOCAL matrices; the root chain carries the actor's placement (game units, Y down).
/// </summary>
public static unsafe class Skeleton {
    public static Matrix4x4 load(float* m) => new(
        m[0],  m[1],  m[2],  m[3],
        m[4],  m[5],  m[6],  m[7],
        m[8],  m[9],  m[10], m[11],
        m[12], m[13], m[14], m[15]);

    /// <summary>
    ///     The instance's m_localToWorldMatrix (+4 → PWorldMatrix, a column-major 4x3: three axis columns then the
    ///     translation column), as a row-vector <see cref="Matrix4x4"/>; identity if unreadable.
    /// </summary>
    public static Matrix4x4 local_to_world(nint inst) {
        nint wm = Mem.ptr_at(inst + 4);
        if (!Mem.readable(wm, 48)) return Matrix4x4.Identity;
        float* m = (float*)wm;
        return new Matrix4x4(
            m[0], m[1], m[2],  0,
            m[3], m[4], m[5],  0,
            m[6], m[7], m[8],  0,
            m[9], m[10], m[11], 1);
    }

    /// <summary>Joint matrices in the instance's world space (pose composed along the hierarchy, then m_localToWorldMatrix).</summary>
    public static bool world_pose_l2w(nint inst, out Matrix4x4[] world, out int[] parents) {
        if (!world_pose(inst, out world, out parents)) return false;
        Matrix4x4 l2w = local_to_world(inst);
        for (int j = 0; j < world.Length; j++) world[j] *= l2w;
        return true;
    }

    /// <summary>Model-space joint matrices (pose composed along the hierarchy) and parent indices.</summary>
    public static bool world_pose(nint inst, out Matrix4x4[] world, out int[] parents) {
        world = []; parents = [];
        if (!GameAddrs.is_mesh_instance(inst, out nint mesh, out int joints, out nint pose)) return false;
        int* par = (int*)Mem.ptr_at(mesh + 0x2C);
        world   = new Matrix4x4[joints];
        parents = new int[joints];
        for (int j = 0; j < joints; j++) {
            parents[j] = par[j];
            Matrix4x4 local = load((float*)(pose + j * 64));
            int p = par[j];
            world[j] = p >= 0 && p < j ? local * world[p] : local;
        }
        return true;
    }
}
