using System.Runtime.InteropServices;

namespace FFXO.Core;

/// <summary>
///     NPC spawner (plan B4): characters that are not in the map's event at all. EXPERIMENT: an actor made with the CHR
///     system's own allocator, owned by no event worker, to see whether the game updates and draws it.
///     <list type="bullet">
///       <item><c>FUN_00825650(model, owner)</c>: <c>Ch_Allocate(model)</c> (FUN_00824f90; loads the model's data
///       synchronously if it is not resident, falls back to model 1 if it does not exist) and stores the owner worker
///       index at actor +0x190. The script call loadModel (Std 0x0001) uses it.</item>
///       <item><c>FUN_0082b480(chr, x, y, z)</c> sets the position; setPosition (Std 0x0013) follows it with
///       <c>FUN_00824650(chr)</c>.</item>
///       <item><c>FUN_00837ac0(chr, motion)</c> plays a motion (playActorMotion 0x5047); <c>FUN_0082b080(chr)</c>
///       goes back to the default one (0x504B).</item>
///       <item><c>FUN_008266f0(chr)</c> is <c>Ch_Dispose</c>.</item>
///     </list>
/// </summary>
public static unsafe class Npcs {
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] private delegate nint d_create(int model, int owner);
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] private delegate void d_pos(nint chr, float x, float y, float z);
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] private delegate void d_chr(nint chr);
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] private delegate void d_motion(nint chr, int motion);

    private static d_create? _create;
    private static d_pos? _set_pos;
    private static d_chr? _settle, _dispose, _default_motion;
    private static d_motion? _motion;

    public static Action<string>? log;
    private static readonly List<(nint chr, float y)> _spawned = new();

    // Each frame the game sets an actor in floor mode 0 (+0x182) down to its floor height (+0x16C) when that is
    // above it, unless +0x194 bit 0x80 is set (decomp: the actor pass after FUN_00835bb0). A script-made NPC gets
    // its floor height through its worker; a spawned one never does, so +0x16C stays 0 and the actor sank to y = 0.
    private const int FLOOR_Y = 0x16C;

    private static void bind() {
        _create ??= new FhCallHandle<d_create>(new FhCallLocation(0x425650, 0)).fnptr;
        _set_pos ??= new FhCallHandle<d_pos>(new FhCallLocation(0x42B480, 0)).fnptr;
        _settle ??= new FhCallHandle<d_chr>(new FhCallLocation(0x424650, 0)).fnptr;
        _dispose ??= new FhCallHandle<d_chr>(new FhCallLocation(0x4266F0, 0)).fnptr;
        _default_motion ??= new FhCallHandle<d_chr>(new FhCallLocation(0x42B080, 0)).fnptr;
        _motion ??= new FhCallHandle<d_motion>(new FhCallLocation(0x437AC0, 0)).fnptr;
    }

    /// <summary>Makes an actor of <paramref name="model"/> at <paramref name="pos"/> (game space). Null on failure.</summary>
    public static Actor* spawn(int model, Vector3 pos) {
        bind();
        nint chr = _create!(model, 0xFFFF);
        if (chr == 0) { log?.Invoke($"Npcs: model {model:X4} could not be made"); return null; }
        _set_pos!(chr, pos.X, pos.Y, pos.Z);
        _settle!(chr);
        _default_motion!(chr);
        *(float*)(chr + FLOOR_Y) = pos.Y;
        _spawned.Add((chr, pos.Y));
        var a = (Actor*)chr;
        log?.Invoke($"Npcs: spawned model {model:X4} as chr {a->chr_id:X4} at {pos:0.0} (actor {chr:X})");
        return a;
    }

    public static void motion(Actor* a, int motion) { bind(); if (a != null) _motion!((nint)a, motion); }

    public static void despawn_all() {
        bind();
        int removed = 0;
        foreach (var (chr, _) in _spawned) {
            // only an actor that is still ours: in use, and owned by no worker (a slot the game reused has an owner)
            if (!GameAddrs.actor_in_use((Actor*)chr) || *(ushort*)(chr + 0x190) != 0xFFFF) continue;
            _dispose!(chr);
            removed++;
        }
        log?.Invoke($"Npcs: removed {removed} of {_spawned.Count}");
        _spawned.Clear();
    }

    /// <summary>
    ///     Forget spawned actors: the CHR system frees every actor when an event ends. Called at every scene init
    ///     (Maps), a load and a return to title.
    /// </summary>
    public static void map_changed() => _spawned.Clear();

    /// <summary>Every frame: keep each spawned actor's floor height where it was placed (see <see cref="FLOOR_Y"/>).</summary>
    public static void update() {
        foreach (var (chr, y) in _spawned)
            if (GameAddrs.actor_in_use((Actor*)chr) && *(ushort*)(chr + 0x190) == 0xFFFF) *(float*)(chr + FLOOR_Y) = y;
    }
}
