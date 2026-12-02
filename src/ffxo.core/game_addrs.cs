namespace FFXO.Core;

/// <summary>
///     Game addresses we found ourselves that Fahrenheit does not expose yet.
///     Offsets are relative to FFX.exe's base (as with <c>FhUtil.get_at</c>); see docs/re/ffx-exe.md.
/// </summary>
public static unsafe class GameAddrs {
    /// <summary>Number of actor slots in <see cref="Globals.actors"/>, set by the actor table allocator (FUN_00825670).</summary>
    public const nint ACTOR_COUNT = 0x1FC44E0;

    /// <summary>Size of one actor slot (the game prints <c>sizeof(CHR)=880</c>).</summary>
    public const int ACTOR_SIZE = 0x880;

    public static int actor_count => FhUtil.get_at<int>(ACTOR_COUNT);

    /// <summary>The in-use flag is the byte at +2 (Fahrenheit reads it as a ushort).</summary>
    public static bool actor_in_use(Actor* a) => *((byte*)a + 2) != 0;
}
