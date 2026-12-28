from ipaddress import ip_interface

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc

from suzieq.engines.pandas.engineobj import SqPandasEngine
from suzieq.shared.utils import (TrustedQuery,
                                 convert_macaddr_format_to_colon,
                                 build_query_str)


class AddressObj(SqPandasEngine):
    '''Backend to process/analyze Address table data'''

    @staticmethod
    def table_name():
        '''Table name'''
        return 'address'

    def addr_type(self, addr: list) -> list:
        '''Return IP version of address, or 0 if MAC addr'''
        rslt = []
        for a in addr:
            try:
                ipa = ip_interface(a)
                rslt.append(ipa._version)
            except ValueError:
                rslt.append(0)
        return rslt

    # pylint: disable=too-many-statements
    def get(self, **kwargs) -> pd.DataFrame:
        """Retrieve the dataframe that matches a given IPv4/v6/MAC address"""

        addr = kwargs.pop("address", [])
        prefix = kwargs.pop("prefix", [])
        columns = kwargs.pop("columns", [])
        ipvers = kwargs.pop("ipvers", "")
        user_query = kwargs.pop("query_str", "")

        if user_query:
            if user_query.startswith('"') and user_query.endswith('"'):
                user_query = user_query[1:-1]

        vrf = kwargs.pop("vrf", "")

        addnl_fields = []
        fields = self.schema.get_display_fields(columns)
        self._add_active_to_fields(kwargs.get('view', self.iobj.view),
                                   fields, addnl_fields)

        if prefix:
            addr_types = self.addr_type(prefix)
        else:
            addr_types = self.addr_type(addr)

        # Always include ip or mac addresses in the dataframe
        # if there is a filter on them

        for x in ['ipAddressList', 'ip6AddressList', 'macaddr']:
            if x not in fields:
                addnl_fields.append(x)

        user_query_cols = self._get_user_query_cols(user_query)
        addnl_fields += [x for x in user_query_cols if x not in addnl_fields]

        df = super().get(addnl_fields=addnl_fields, columns=fields,
                         **kwargs)

        if df.empty or 'error' in df:
            return df

        # pylint: disable=no-member
        df['v4addrlen'] = pc.list_value_length(
            pa.array(df.ipAddressList)).to_pandas()
        # pylint: disable=no-member
        df['v6addrlen'] = pc.list_value_length(
            pa.array(df.ip6AddressList)).to_pandas()

        df = (
            df.query('v4addrlen > 0 or v6addrlen > 0')
            .reset_index(drop=True)
        )

        if 'master' in df.columns:
            df = df.rename({'master': 'vrf'}, axis=1) \
                   .replace({'vrf': {'': 'default'}})
            df.loc[(df.vrf == 'bridge') |
                   ((df.ipAddressList.str.len() == 0)
                    & (df.ip6AddressList.str.len() == 0)),
                   'vrf'] = ''

        query_str = build_query_str([], self.schema, vrf=vrf)

        addrcols = []
        if 4 in addr_types or ipvers in ["v4", ""]:
            # df = df.explode('ipAddressList').fillna({'ipAddressList': ''})
            addrcols.append('ipAddressList')

        if 6 in addr_types or ipvers in ["v6", ""]:
            # df = df.explode('ip6AddressList').fillna({'ip6AddressList': ''})
            addrcols.append('ip6AddressList')

        if ('ipAddress' in columns or (columns == ['*'])) and not ipvers:
            ndf = pd.DataFrame(df[addrcols].agg(
                self._merge_address_cols, axis=1),
                columns=['ipAddress'])
            df = pd.concat([df, ndf], axis=1)

        v4addr = []
        v6addr = []
        subnet_filters = []

        # Address and prefix filtering are mutual exclusive
        if addr:
            macaddr = []
            for i, a in enumerate(addr):
                if addr_types[i] == 0:
                    # convert the macaddr format to internal format
                    a = convert_macaddr_format_to_colon(a)
                    macaddr.append(a)
                elif addr_types[i] == 4:
                    if '/' not in a:
                        a += '/'
                    v4addr.append(a)
                elif addr_types[i] == 6:
                    if '/' not in a:
                        a += '/'
                    v6addr.append(a)

            # IMPORTANT: Don't mess with this order of query.
            # Some bug in pandas prevents it from working if
            # macaddr isn't first and your query
            # contains both a macaddr and an IP address.
            dfmac = dfv4 = dfv6 = pd.DataFrame()

            if macaddr:
                dfmac = df[df.macaddr.isin(macaddr)]

            if v4addr:
                dfv4 = df[df.ipAddressList.apply(
                    lambda x, addrs: any(a.startswith(tuple(addrs))
                                         for a in x), args=(v4addr,))]
            if v6addr:
                dfv6 = df[df.ip6AddressList.apply(
                    lambda x, addrs: any(a.startswith(tuple(addrs))
                                         for a in x), args=(v6addr,))]
            if v4addr or v6addr or macaddr:
                df = pd.concat([dfv4, dfv6, dfmac])
        elif prefix:
            for i, a in enumerate(prefix):
                if addr_types[i] == 4:
                    v4addr.append(a)
                elif addr_types[i] == 6:
                    v6addr.append(a)

            # Built as masks (see _in_any_subnet), not as query strings, so
            # that user-supplied prefixes are never evaluated as code.
            if v4addr:
                subnet_filters.append(('ipAddressList', v4addr))
            if v6addr:
                subnet_filters.append(('ip6AddressList', v6addr))

        if not query_str and not subnet_filters:
            if ipvers == "v4":
                query_str = TrustedQuery('ipAddressList.str.len() != 0')
            elif ipvers == "v6":
                query_str = TrustedQuery('ip6AddressList.str.len() != 0')
            elif ipvers == "l2":
                query_str = TrustedQuery('macaddr.str.len() != 0')

        if query_str:
            df = self._handle_user_query_str(df, query_str)

        if subnet_filters:
            mask = pd.Series(False, index=df.index)
            for col, nets in subnet_filters:
                mask |= self._in_any_subnet(df[col], nets)
            df = df[mask]

        df = self._handle_user_query_str(df, user_query)
        return df.reset_index(drop=True)[fields]

    def unique(self, **kwargs) -> pd.DataFrame:
        """Specific here only if columns=vrf to filter out non-routed if"""
        columns = kwargs.pop('columns', [])
        ipvers = kwargs.pop('ipvers', '')

        if 'ipAddress' in columns:
            if 'v4' in ipvers:
                columns = ['ipAddressList']
            elif 'v6' in ipvers:
                columns = ['ip6AddressList']

        if columns == ['vrf']:
            vrf_query_str = TrustedQuery(
                '(ipAddressList.str.len() != 0 or '
                'ip6AddressList.str.len() != 0)')
            kwargs['get_query_str'] = vrf_query_str
        return super().unique(ipvers=ipvers, columns=columns, **kwargs)

    def summarize(self, **kwargs) -> pd.DataFrame:
        """Summarize address related info"""

        self._init_summarize(**kwargs)
        if self.summary_df.empty:
            return self.summary_df

        self._add_field_to_summary('hostname', 'nunique', 'deviceCnt')
        self._add_field_to_summary('hostname', 'count', 'addressCnt')
        self._add_field_to_summary('macaddr', 'nunique', 'uniqueIfMacCnt')

        v6df = self.summary_df.explode('ip6AddressList') \
            .dropna(how='any') \
            .query('~ip6AddressList.str.startswith("fe80")')
        if not v6df.empty:
            v6device = v6df.groupby(by=['namespace'])['hostname'].nunique()
            v6addr = v6df.groupby(by=['namespace'])['ip6AddressList'].nunique()
            for i in self.ns.keys():
                self.ns[i].update(
                    {'deviceWithv6AddressCnt': v6device.get(i, 0)})
                self.ns[i].update({'uniqueV6AddressCnt': v6addr.get(i, 0)})
        else:
            for i in self.ns.keys():
                self.ns[i].update({'deviceWithv6AddressCnt': 0})
                self.ns[i].update({'uniqueV6AddressCnt': 0})

        v4df = self.summary_df.explode('ipAddressList') \
            .dropna(how='any') \
            .query('ipAddressList.str.len() != 0')
        if not v4df.empty:
            v4device = v4df.groupby(by=['namespace'])['hostname'].nunique()
            v4addr = v4df.groupby(by=['namespace'])['ipAddressList'].nunique()
            for i in self.ns.keys():
                self.ns[i].update(
                    {'deviceWithv4AddressCnt': v4device.get(i, 0)})
                self.ns[i].update({'uniqueV4AddressCnt': v4addr.get(i, 0)})

            v4df['prefixlen'] = v4df.ipAddressList.str.split('/').str[1]

            # this doesn't work if we've filtered by namespace
            #  pandas complains about an index problem
            #  so instead we have the more complicated expression below
            #  they are equivalent
            # v4pfx = v4df.groupby(by=['namespace'])['prefixlen'] \
            #             .value_counts().rename('count').reset_index()
            v4pfx = v4df.groupby(by=['namespace', 'prefixlen'],
                                 as_index=False)['ipAddressList'].count() \
                .dropna()
            v4pfx = v4pfx.rename(columns={'ipAddressList': 'count'})
            v4pfx['count'] = v4pfx['count'].astype(int)
            # stable sort: ties on count keep the groupby (prefixlen) order,
            # so the output doesn't depend on the CPU's quicksort variant
            v4pfx = v4pfx.sort_values(by=['count'], ascending=False,
                                      kind='stable')

            for i in self.ns.keys():
                cnts = []
                v4pfx[v4pfx['namespace'] == i].apply(
                    lambda x: cnts.append(x['prefixlen']), axis=1, args=cnts)
                self.ns[i].update({'subnetsUsed': cnts})
                cnts = []
                v4pfx[v4pfx['namespace'] == i].apply(
                    lambda x: cnts.append({x['prefixlen']: x['count']}),
                    axis=1, args=cnts)
                self.ns[i].update({'subnetTopCounts': cnts[:3]})
        else:
            for i in self.ns.keys():
                self.ns[i].update({'deviceWithv4AddressCnt': 0})
                self.ns[i].update({'uniqueV4AddressCnt': 0})
                self.ns[i].update({'subnetsUsed': []})
                self.ns[i].update({'subnetTopCounts': []})

        self.summary_row_order = ['deviceCnt', 'addressCnt',
                                  'uniqueV4AddressCnt', 'uniqueV6AddressCnt',
                                  'uniqueIfMacCnt',
                                  'deviceWithv4AddressCnt',
                                  'deviceWithv6AddressCnt', 'subnetsUsed',
                                  'subnetTopCounts']
        self._post_summarize(check_empty_col='addressCnt')
        return self.ns_df.convert_dtypes()

    def _merge_address_cols(self, df: pd.DataFrame) -> np.array:
        res = np.append(np.array([]), df.values[0])
        return np.append(res, df.values[1])
