import { useInfiniteQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { useId, useState, type FormEvent } from "react";
import { ApiError } from "../api/client";
import {
  inviteFormSchema,
  inviteSchema,
  invitesSchema,
  memberSchema,
  membersSchema,
  roleSchema,
  type Institution,
  type Invite,
  type Member,
  type Role,
} from "../api/schemas";
import { fieldErrors } from "../auth/formErrors";
import { ErrorText } from "../components/ErrorText";
import { Field } from "../components/Field";
import { useStepUp } from "../components/StepUp";
import { usePanel } from "../context";
import type { Route } from "../router";

const PAGE = 100;
const ROLES = roleSchema.options;

export function membersPath(institutionId: string): string {
  return `/institutions/${institutionId}`;
}

/** The answer a cancelled step-up dialog leaves: not an error to show. */
function shown(error: unknown): unknown {
  return error instanceof ApiError && error.code === "step_up_cancelled" ? null : error;
}

/** Members and invites of an institution (SEC-049, API-061, Spec 05 section 6.1). Owners only: the
 * server decides; for other roles the screen says so without asking. */
export function Members({ institution, navigate }: { institution: Institution; navigate: (route: Route) => void }) {
  const { t } = usePanel();
  return (
    <section aria-labelledby="jb-members-title">
      <h1 id="jb-members-title">{t.members}</h1>
      {institution.role === "owner" ? (
        <>
          <p>{t.membersIntro}</p>
          <MemberList institution={institution} navigate={navigate} />
          <InviteList institution={institution} />
        </>
      ) : (
        <p>{t.ownersOnly}</p>
      )}
    </section>
  );
}

function MemberList({ institution, navigate }: { institution: Institution; navigate: (route: Route) => void }) {
  const { api, t, lang } = usePanel();
  const client = useQueryClient();
  const [run, dialog] = useStepUp();
  const [notice, setNotice] = useState<string | null>(null);
  const [removing, setRemoving] = useState<Member | null>(null);
  const base = membersPath(institution.id);
  const list = useInfiniteQuery({
    queryKey: ["members", institution.id],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam, signal }) => {
      const query = new URLSearchParams({ limit: String(PAGE) });
      if (pageParam) query.set("cursor", pageParam);
      return api.get(`${base}/members?${query.toString()}`, membersSchema, signal);
    },
    getNextPageParam: (page) => page.next_cursor,
  });
  const changeRole = useMutation({
    mutationFn: ({ member, role }: { member: Member; role: Role }) =>
      run(() => api.post(`${base}/members/${member.id}/role`, memberSchema, { role })),
    onSuccess: async (changed) => {
      setNotice(t.roleChanged(changed.email, t.role[changed.role]));
      await client.invalidateQueries({ queryKey: ["members", institution.id] });
      // A former owner's invites are revoked with the demotion (services/identity/members.py).
      await client.invalidateQueries({ queryKey: ["invites", institution.id] });
      // My own role may have changed: the institution list carries it (and the menu reads it).
      if (changed.is_me) await client.invalidateQueries({ queryKey: ["institutions"] });
    },
  });
  const items = list.data?.pages.flatMap((page) => page.items) ?? [];
  const when = (iso: string) => new Date(iso).toLocaleDateString(lang === "tr" ? "tr-TR" : "en-GB");
  return (
    <>
      <h2>{t.memberList}</h2>
      <p role="status" className="jb-notice">
        {notice}
      </p>
      <ErrorText error={list.error ?? shown(changeRole.error)} />
      {list.isPending ? <p role="status">{t.loading}</p> : null}
      {items.length > 0 ? (
        <div className="jb-scroll">
          <table className="jb-table">
            <thead>
              <tr>
                <th scope="col">{t.email}</th>
                <th scope="col">{t.memberRole}</th>
                <th scope="col">{t.memberMfa}</th>
                <th scope="col">{t.memberJoined}</th>
                <th scope="col">
                  <span className="jb-visually-hidden">{t.removeMember}</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {items.map((member) => (
                <tr key={member.id}>
                  <td>
                    {member.email}
                    {member.is_me ? <span className="jb-badge">{t.you}</span> : null}
                  </td>
                  <td>
                    <RoleCell
                      member={member}
                      busy={changeRole.isPending}
                      onChange={(role) => {
                        setNotice(null);
                        changeRole.mutate({ member, role });
                      }}
                    />
                  </td>
                  <td>{member.totp_enabled ? t.mfaOn : t.mfaOff}</td>
                  <td>{when(member.joined_at)}</td>
                  <td>
                    <button
                      type="button"
                      className="jb-secondary"
                      aria-label={t.removeMemberNamed(member.email)}
                      onClick={() => {
                        setNotice(null);
                        changeRole.reset(); // an earlier refusal is not about this removal
                        setRemoving(member);
                      }}
                    >
                      {t.removeMember}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
      {list.hasNextPage ? (
        <button type="button" onClick={() => void list.fetchNextPage()} disabled={list.isFetchingNextPage}>
          {list.isFetchingNextPage ? t.loading : t.loadMore}
        </button>
      ) : null}
      {removing ? (
        <RemoveMember
          key={removing.id}
          institution={institution}
          member={removing}
          run={run}
          onCancel={() => setRemoving(null)}
          onRemoved={async (member) => {
            setRemoving(null);
            if (member.is_me) {
              // I left: this institution is no longer mine to see.
              await client.invalidateQueries({ queryKey: ["institutions"] });
              navigate({ name: "home" });
              return;
            }
            setNotice(t.memberRemoved(member.email));
            await client.invalidateQueries({ queryKey: ["members", institution.id] });
            // The invites the member sent are revoked with them.
            await client.invalidateQueries({ queryKey: ["invites", institution.id] });
          }}
        />
      ) : null}
      {dialog}
    </>
  );
}

function RoleCell({ member, busy, onChange }: { member: Member; busy: boolean; onChange: (role: Role) => void }) {
  const { t } = usePanel();
  const id = useId();
  const [role, setRole] = useState<Role>(member.role);
  return (
    <span className="jb-row-actions">
      <label htmlFor={id} className="jb-visually-hidden">
        {t.roleOf(member.email)}
      </label>
      <select id={id} value={role} onChange={(event) => setRole(roleSchema.parse(event.target.value))}>
        {ROLES.map((r) => (
          <option key={r} value={r}>
            {t.role[r]}
          </option>
        ))}
      </select>
      {role !== member.role ? (
        <button type="button" className="jb-primary" disabled={busy} onClick={() => onChange(role)}>
          {t.save}
        </button>
      ) : null}
    </span>
  );
}

function RemoveMember({
  institution,
  member,
  run,
  onCancel,
  onRemoved,
}: {
  institution: Institution;
  member: Member;
  run: <T>(action: () => Promise<T>) => Promise<T>;
  onCancel: () => void;
  onRemoved: (member: Member) => Promise<void>;
}) {
  const { api, t } = usePanel();
  const [typed, setTyped] = useState("");
  const remove = useMutation({
    mutationFn: () => run(() => api.send(`${membersPath(institution.id)}/members/${member.id}/remove`, { confirm_email: typed.trim() })),
    onSuccess: () => onRemoved(member),
  });
  // API-061: no browser confirm(); the address typed in full is the confirmation (the server
  // checks it too, case aside).
  const matches = typed.trim().toLowerCase() === member.email.toLowerCase();
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (matches && !remove.isPending) remove.mutate();
  };
  return (
    <form className="jb-panel-form jb-danger-zone" onSubmit={submit} noValidate aria-labelledby="jb-remove-member-title">
      <h2 id="jb-remove-member-title">{t.removeMemberTitle(member.email)}</h2>
      <p>{member.is_me ? t.removeSelfIntro : t.removeMemberIntro}</p>
      <ErrorText error={shown(remove.error)} />
      <Field label={t.confirmMemberEmail} name="confirm_email" value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" />
      <p className="jb-row-actions">
        <button type="submit" className="jb-danger" disabled={!matches || remove.isPending}>
          {t.removeMember}
        </button>
        <button type="button" onClick={onCancel}>
          {t.cancel}
        </button>
      </p>
    </form>
  );
}

function InviteList({ institution }: { institution: Institution }) {
  const { api, t, lang } = usePanel();
  const client = useQueryClient();
  const [run, dialog] = useStepUp();
  const [notice, setNotice] = useState<string | null>(null);
  const [email, setEmail] = useState("");
  const [role, setRole] = useState<Role>("viewer");
  const [errors, setErrors] = useState<Record<string, string>>({});
  const roleId = useId();
  const base = membersPath(institution.id);
  const list = useInfiniteQuery({
    queryKey: ["invites", institution.id],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam, signal }) => {
      const query = new URLSearchParams({ limit: String(PAGE) });
      if (pageParam) query.set("cursor", pageParam);
      return api.get(`${base}/invites?${query.toString()}`, invitesSchema, signal);
    },
    getNextPageParam: (page) => page.next_cursor,
  });
  const create = useMutation({
    // Seating an owner needs a fresh code (SEC-045); the other roles go straight through.
    mutationFn: (body: { email: string; role: Role }) => run(() => api.post(`${base}/invites`, inviteSchema, body)),
    onSuccess: async (invite) => {
      setEmail("");
      setRole("viewer");
      setNotice(t.inviteSent(invite.email));
      await client.invalidateQueries({ queryKey: ["invites", institution.id] });
    },
  });
  const revoke = useMutation({
    mutationFn: (invite: Invite) => api.send(`${base}/invites/${invite.id}/revoke`),
    onSuccess: async (_, invite) => {
      setNotice(t.inviteRevoked(invite.email));
      await client.invalidateQueries({ queryKey: ["invites", institution.id] });
    },
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (create.isPending) return;
    setNotice(null);
    const parsed = inviteFormSchema.safeParse({ email, role });
    setErrors(parsed.success ? {} : fieldErrors(parsed.error, t));
    if (parsed.success) create.mutate(parsed.data);
  };
  const items = list.data?.pages.flatMap((page) => page.items) ?? [];
  const when = (iso: string) => new Date(iso).toLocaleString(lang === "tr" ? "tr-TR" : "en-GB");
  return (
    <>
      <h2>{t.invites}</h2>
      <p role="status" className="jb-notice">
        {notice}
      </p>
      <ErrorText error={list.error ?? revoke.error} />
      {list.isSuccess && items.length === 0 ? <p>{t.noInvites}</p> : null}
      {items.length > 0 ? (
        <div className="jb-scroll">
          <table className="jb-table">
            <thead>
              <tr>
                <th scope="col">{t.email}</th>
                <th scope="col">{t.memberRole}</th>
                <th scope="col">{t.inviteExpires}</th>
                <th scope="col">
                  <span className="jb-visually-hidden">{t.revokeInvite}</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {items.map((invite) => (
                <tr key={invite.id}>
                  <td>{invite.email}</td>
                  <td>{t.role[invite.role]}</td>
                  <td>{when(invite.expires_at)}</td>
                  <td>
                    <button
                      type="button"
                      className="jb-secondary"
                      disabled={revoke.isPending}
                      aria-label={t.revokeInviteFor(invite.email)}
                      onClick={() => {
                        setNotice(null);
                        revoke.mutate(invite);
                      }}
                    >
                      {t.revokeInvite}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
      {list.hasNextPage ? (
        <button type="button" onClick={() => void list.fetchNextPage()} disabled={list.isFetchingNextPage}>
          {list.isFetchingNextPage ? t.loading : t.loadMore}
        </button>
      ) : null}
      <form className="jb-panel-form" onSubmit={submit} noValidate aria-labelledby="jb-invite-title">
        <h3 id="jb-invite-title">{t.newInvite}</h3>
        <p>{t.newInviteIntro}</p>
        <ErrorText error={shown(create.error)} />
        <Field label={t.email} name="email" type="email" value={email} onChange={(e) => setEmail(e.target.value)} error={errors.email} autoComplete="off" required />
        <div className="jb-field">
          <label htmlFor={roleId}>{t.memberRole}</label>
          <select id={roleId} value={role} onChange={(event) => setRole(roleSchema.parse(event.target.value))}>
            {ROLES.map((r) => (
              <option key={r} value={r}>
                {t.role[r]}
              </option>
            ))}
          </select>
        </div>
        <button type="submit" className="jb-primary" disabled={create.isPending}>
          {t.sendInvite}
        </button>
      </form>
      {dialog}
    </>
  );
}
